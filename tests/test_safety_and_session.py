import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pydirectinput
import pytest

from test_background import target
from taffi_mouse.app3 import Taffi3App, STATE_IDLE, STATE_PAUSED, STATE_PLAYING
from taffi_mouse.background import BackgroundBindingError, BackgroundInputDriver, WindowBindingSession
from taffi_mouse.database import Database
from taffi_mouse.input_driver import SafeInputDriver
from taffi_mouse.player import Player
from taffi_mouse.recorder import Recorder
from taffi_mouse.utils import is_corner_failsafe


def wait_for(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "Timed out waiting for playback"
        time.sleep(0.005)


@pytest.fixture
def playback(tmp_path):
    db = Database(tmp_path / "safety.db")
    macro_id = db.create_macro("safety checks")
    macro = db.get_macro(macro_id)
    messages = []
    player = Player(db, messages.append, lambda *_: None, lambda _: None, lambda: {})
    try:
        yield player, macro, db, messages
    finally:
        player.stop()
        if player.thread:
            player.thread.join(3)
        db.close()


@pytest.mark.parametrize("backend", ["foreground", "background"])
@pytest.mark.parametrize("phase", ["countdown", "paused", "wait", "loop_gap"])
def test_corner_emergency_stops_all_waiting_phases(backend, phase, target, playback):
    player, macro, db, messages = playback
    ready = threading.Event()
    corner = threading.Event()
    player.progress_callback = lambda *_: ready.set()
    events = [{"type": "wait", "duration": 5 if phase in ("paused", "wait") else 0, "time": 0}]
    settings = {"input_backend": backend, "background_binding": target.binding,
                "countdown": 5 if phase == "countdown" else 0,
                "playback_mode": "loop" if phase == "loop_gap" else "single", "loop_interval": 5}
    if phase == "paused":
        def pause(*_):
            player.pause_event.set()
            ready.set()
        player.progress_callback = pause
    with patch("taffi_mouse.player.is_corner_failsafe", side_effect=corner.is_set), \
         patch("taffi_mouse.player.SafeInputDriver"):
        player.start(macro, events, settings)
        if phase == "countdown":
            wait_for(lambda: any("秒后开始" in text for text in messages))
        else:
            assert ready.wait(2)
        if phase == "loop_gap":
            time.sleep(0.05)
        corner.set()
        player.thread.join(2)
        assert not player.thread.is_alive()
        assert player.emergency_reason == "触发屏幕角落急停"
        assert any("已急停" in text for text in messages)
        assert not player.pause_event.is_set()
        assert db.list_runs(macro.id)[0].status == "emergency"


def test_background_corner_releases_held_mouse_and_key(target, playback):
    player, macro, _, _ = playback
    corner = threading.Event()
    x, y = target.point()
    events = [{"type": "mouse", "action": "down", "x": x, "y": y, "time": 0},
              {"type": "key", "action": "down", "key": "a", "time": 0.01},
              {"type": "wait", "duration": 5, "time": 0.02}]
    with patch("taffi_mouse.player.is_corner_failsafe", side_effect=corner.is_set):
        player.start(macro, events, {"input_backend": "background", "background_binding": target.binding, "countdown": 0})
        wait_for(lambda: bool(player.driver.pressed_keys))
        corner.set()
        player.thread.join(2)
        assert not player.thread.is_alive()
    delivered = target.events()
    assert any(event[1] == 0x202 for event in delivered)
    assert any(event[1] == 0x101 and event[2] == ord("A") for event in delivered)
    assert not player.driver.pressed_keys and not player.driver.mouse_buttons


@pytest.mark.parametrize("backend", ["foreground", "background"])
def test_esc_hotkey_signals_immediately_and_stops_both_backends(backend, target, playback):
    player, macro, _, _ = playback
    with patch("taffi_mouse.player.is_corner_failsafe", return_value=False), \
         patch("taffi_mouse.player.SafeInputDriver"), \
         patch("taffi_mouse.app3.pynput_keyboard.GlobalHotKeys") as hotkeys:
        player.start(macro, [{"type": "wait", "duration": 5, "time": 0}],
                     {"input_backend": backend, "background_binding": target.binding, "countdown": 0})
        app = Taffi3App.__new__(Taffi3App)
        app.state = STATE_PAUSED
        app.player = player
        app.recorder = SimpleNamespace(running=False)
        app.root = SimpleNamespace(after=Mock())
        app.install_hotkeys()
        mapping = hotkeys.call_args.args[0]
        mapping["<esc>"]()
        # No Tk callback has executed, yet playback must already be stopped.
        assert app.root.after.call_count == 1 and player.stop_event.is_set()
        assert "<ctrl>+<shift>+<f12>" not in mapping
        player.thread.join(2)
        assert not player.thread.is_alive()
        assert player.emergency_reason == "Esc 急停"
        filtering = hotkeys.call_args.kwargs["win32_event_filter"]
        assert filtering(0x100, SimpleNamespace(flags=0))
        assert not filtering(0x100, SimpleNamespace(flags=0x10))


def test_foreground_cleanup_still_releases_inputs_at_a_corner():
    driver = SafeInputDriver()
    driver.pressed_keys.add("a")
    driver.mouse_buttons.add("left")
    driver.stop_event.set()
    with patch("pydirectinput.failSafeCheck", side_effect=pydirectinput.FailSafeException), \
         patch("pydirectinput.SendInput", return_value=1) as send:
        driver.release_all()
    assert send.call_count == 2
    assert not driver.pressed_keys and not driver.mouse_buttons


def test_background_text_remains_interruptible(target, playback):
    player, macro, _, _ = playback
    corner = threading.Event()
    x, y = target.point(50, 135)
    events = [{"type": "mouse", "action": "down", "x": x, "y": y, "time": 0},
              {"type": "mouse", "action": "up", "x": x, "y": y, "time": 0.01},
              {"type": "text", "text": "a" * 1000, "time": 0.02}]
    with patch("taffi_mouse.player.is_corner_failsafe", side_effect=corner.is_set):
        player.start(macro, events, {"input_backend": "background", "background_binding": target.binding, "countdown": 0})
        wait_for(lambda: bool(target.request("text")))
        corner.set()
        player.thread.join(2)
        assert not player.thread.is_alive()
    assert 0 < len(target.request("text")) < 1000
    assert player.emergency_reason


def test_foreground_text_fallback_stops_after_corner_emergency(playback):
    player, macro, _, _ = playback
    corner = threading.Event()
    written = []

    def write(char, **_):
        written.append(char)
        corner.set()

    with patch("taffi_mouse.player.is_corner_failsafe", side_effect=corner.is_set), \
         patch("taffi_mouse.input_driver.read_clipboard_text", return_value=None), \
         patch("taffi_mouse.input_driver.write_clipboard_text", return_value=False), \
         patch("taffi_mouse.input_driver.pyautogui.write", side_effect=write):
        player.start(macro, [{"type": "text", "text": "a" * 1000, "time": 0}], {"countdown": 0})
        player.thread.join(2)
        assert not player.thread.is_alive()
    assert 0 < len(written) < 1000
    assert player.emergency_reason == "触发屏幕角落急停"


def test_reserved_esc_key_is_not_recorded():
    from pynput import keyboard

    recorder = Recorder(Mock(), lambda *_: False, lambda: 0.05)
    recorder.running = True
    recorder._on_press(keyboard.Key.esc)
    recorder._on_release(keyboard.Key.esc)
    recorder.on_event.assert_not_called()


def test_session_reuses_binding_for_different_scripts_and_after_moving(target, playback):
    player, macro, db, _ = playback
    other = db.get_macro(db.create_macro("another script"))
    session = WindowBindingSession()
    session.bind(target.binding)
    original_origin = list(target.binding["origin"])
    x, y = target.point()
    events = [{"type": "mouse", "action": "down", "x": x, "y": y, "time": 0},
              {"type": "mouse", "action": "up", "x": x, "y": y, "time": 0.01}]
    with patch("taffi_mouse.player.is_corner_failsafe", return_value=False):
        for index, script in enumerate((macro, other, macro)):
            if index:
                target.request("move", x=420, y=290)
                target.request("title", title="a changing title")
            info = session.require()
            assert info["origin"] == original_origin
            player.start(script, events, {"input_backend": "background", "background_binding": info, "countdown": 0})
            player.thread.join(2)
            assert not player.thread.is_alive() and not player.failure_message
    assert sum(event[1] == 0x201 for event in target.events()) == 3
    # A fresh application session deliberately has no target.
    with pytest.raises(BackgroundBindingError, match="本次启动尚未绑定"):
        WindowBindingSession().require()


def test_session_clears_closed_target_and_prompts_to_rebind(target):
    session = WindowBindingSession()
    session.bind(target.binding)
    target.request("close")
    with pytest.raises(BackgroundBindingError, match="重新绑定"):
        session.require()
    assert session.current() is None
    assert "重新绑定" in session.invalid_reason


def test_session_rejects_process_restart_even_if_handle_reused(target):
    session = WindowBindingSession()
    session.bind(target.binding)
    with patch("taffi_mouse.background.process_identity", return_value=(target.binding["process"], "new creation time")):
        with pytest.raises(BackgroundBindingError, match="重新绑定"):
            session.require()
    assert session.current() is None


def test_app_uses_one_session_target_across_macro_selection(target):
    app = Taffi3App.__new__(Taffi3App)
    app.binding_session = WindowBindingSession()
    app.binding_session.bind(target.binding)
    app.current_macro = SimpleNamespace(id=1)
    first = app.current_background_binding()
    app.current_macro = SimpleNamespace(id=9)
    assert app.current_background_binding() == first


def test_esc_does_nothing_when_app_is_idle(playback):
    player, *_ = playback
    app = Taffi3App.__new__(Taffi3App)
    app.state = STATE_IDLE
    app.player = player
    app.root = SimpleNamespace(after=Mock())
    app.request_emergency_stop()
    assert not player.stop_event.is_set()
    app.root.after.assert_not_called()


@pytest.mark.parametrize("point,expected", [((0, 0), True), ((1919, 1079), True), ((1919, 0), True),
                                           ((0, 1079), True), ((-1920, 0), True), ((-1, 1079), True),
                                           ((-100, 500), False), ((-100, 0), False), ((960, 540), False)])
def test_corner_detection_uses_real_monitor_corners(point, expected):
    with patch("taffi_mouse.utils.win32api.GetCursorPos", return_value=point), \
         patch("taffi_mouse.utils.win32api.EnumDisplayMonitors", return_value=[
             (1, None, (0, 0, 1920, 1080)), (2, None, (-1920, 0, 0, 1080))]):
        assert is_corner_failsafe() is expected


def test_target_closed_before_playback_prompts_and_never_starts(target):
    app = Taffi3App.__new__(Taffi3App)
    app.binding_session = WindowBindingSession()
    app.binding_session.bind(target.binding)
    app.state = STATE_IDLE
    app.current_macro = SimpleNamespace(id=7)
    app.events = [{"type": "wait", "duration": 1}]
    app.root = object()
    app.player = SimpleNamespace(thread=None, start=Mock())
    app.analyze_current_macro = lambda: {"errors": []}
    app.player_settings = lambda: {"input_backend": "background"}
    app.update_target_summary = Mock()
    app.message = Mock()
    app.show_background_binding = Mock()
    target.request("close")
    with patch("taffi_mouse.app3.messagebox.showwarning") as warning:
        app.start_playback()
    assert "重新绑定" in warning.call_args.args[1]
    assert app.current_background_binding() is None
    app.player.start.assert_not_called()
    app.show_background_binding.assert_called_once()


def test_switching_scripts_and_replaying_never_reopens_binding_dialog(target, playback):
    player, macro, db, _ = playback
    second_macro = db.get_macro(db.create_macro("same session second script"))
    app = Taffi3App.__new__(Taffi3App)
    app.binding_session = WindowBindingSession()
    app.binding_session.bind(target.binding)
    app.current_macro = macro
    app.state = STATE_IDLE
    app.events = [{"type": "wait", "duration": 0, "time": 0}]
    app.player = player
    app.playback_mode_var = SimpleNamespace(get=lambda: "single")
    app.player_settings = lambda: {"input_backend": "background", "countdown": 0}
    app.analyze_current_macro = lambda: {"errors": []}
    app.save_settings = Mock()
    app.message = Mock()
    app.show_background_binding = Mock()
    app.set_state = lambda state: setattr(app, "state", state)
    with patch("taffi_mouse.player.is_corner_failsafe", return_value=False):
        for script in (macro, second_macro, macro):
            app.current_macro = script
            app.state = STATE_IDLE
            app.start_playback()
            assert player.thread is not None
            player.thread.join(2)
            assert not player.thread.is_alive() and not player.failure_message
    app.show_background_binding.assert_not_called()
    assert len(db.list_runs()) == 3
