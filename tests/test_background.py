import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import pytest
import win32api
import win32con
import win32gui

os.environ["APPDATA"] = str(Path(__file__).resolve().parents[1] / "_test_appdata")

from taffi_mouse.background import BackgroundError, BackgroundInputDriver, snapshot_window, list_target_windows, window_under_pointer
from taffi_mouse.database import Database
from taffi_mouse.player import Player
from taffi_mouse.repository import MacroRepository


class Target:
    def __init__(self):
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("native_target.py"))],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8")
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(self.process.stderr.read())
        self.handles = json.loads(line)
        self.binding = snapshot_window(self.handles["root"])

    def request(self, command, **args):
        self.process.stdin.write(json.dumps({"command": command, **args}) + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def events(self):
        time.sleep(0.04)
        return self.request("events")

    def point(self, x=40, y=40):
        ox, oy = self.binding["origin"]
        return ox + x, oy + y


@pytest.fixture
def target():
    value = Target()
    try:
        yield value
    finally:
        if value.process.poll() is None:
            value.request("quit")
        value.process.wait(timeout=5)


def test_covered_child_click_does_not_move_cursor_or_focus(target):
    driver = BackgroundInputDriver(target.binding)
    try:
        cursor = win32api.GetCursorPos()
    except Exception:
        cursor = None  # The desktop sandbox denies reading the user's physical cursor.
    foreground = win32gui.GetForegroundWindow()
    with patch("win32api.SetCursorPos", side_effect=AssertionError("cursor moved")):
        driver.click(*target.point())
    events = target.events()
    click = [e for e in events if e[1] in (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP)]
    assert [e[0] for e in click] == [target.handles["child"]] * 2
    assert [e[2] for e in click] == [win32con.MK_LBUTTON, 0]
    assert all((e[3] & 0xFFFF, (e[3] >> 16) & 0xFFFF) == (20, 20) for e in click)
    assert win32gui.GetForegroundWindow() == foreground
    if cursor is not None:
        assert win32api.GetCursorPos() == cursor


def test_legacy_coordinates_follow_window_after_move(target):
    driver = BackgroundInputDriver(target.binding)
    point = target.point()
    target.request("move", x=420, y=290)
    driver.click(*point)
    assert any(e[0] == target.handles["child"] and e[1] == win32con.WM_LBUTTONDOWN for e in target.events())


def test_legacy_coordinates_scale_with_monitor_resolution(target):
    x, y = target.point(100, 50)
    event = {"type": "mouse", "action": "down", "x": x * 2, "y": y * 2}
    driver = BackgroundInputDriver(target.binding)
    driver.preflight([event], scale_x=0.5, scale_y=0.5)
    checked = dict(event, x=event["x"] // 2, y=event["y"] // 2)
    driver.begin_event(checked)
    driver.mouse_down(checked["x"], checked["y"])
    driver.release_all()
    assert any(e[0] == target.handles["child"] and e[1] == win32con.WM_LBUTTONDOWN for e in target.events())


def test_double_click_is_sent_to_the_bound_child(target):
    driver = BackgroundInputDriver(target.binding)
    driver.click(*target.point())
    driver.click(*target.point())
    clicks = [e for e in target.events() if e[1] in (0x201, 0x203)]
    assert [e[1] for e in clicks] == [0x201, 0x203]
    assert all(e[0] == target.handles["child"] for e in clicks)


def test_unsupported_background_capture_fails_explicitly_under_a_cover(target):
    driver = BackgroundInputDriver(target.binding)
    with pytest.raises(BackgroundError, match="空白画面"):
        driver.screenshot()
    assert any(e[1] == 0x0317 and e[0] == target.handles["root"] for e in target.events())


def test_resize_scales_client_coordinates(target):
    driver = BackgroundInputDriver(target.binding)
    old_w, old_h = target.binding["size"]
    point = target.point(100, 50)
    target.request("resize", width=800, height=500)
    new_w, new_h = driver.client_size()
    assert driver.map_point(*point) == (round(100 * new_w / old_w), round(50 * new_h / old_h))


def test_drag_release_stays_on_original_child_and_stop_releases(target):
    stop = threading.Event()
    driver = BackgroundInputDriver(target.binding, stop)
    driver.mouse_down(*target.point())
    driver.move_to(*target.point(220, 90))
    stop.set()
    driver.release_all()
    driver.mouse_down(*target.point())
    driver.release_all()
    events = target.events()
    assert sum(e[1] == win32con.WM_LBUTTONDOWN for e in events) == 1
    moves = [e for e in events if e[1] == win32con.WM_MOUSEMOVE]
    assert moves[-1][0] == target.handles["child"]
    assert moves[-1][2] & win32con.MK_LBUTTON
    assert any(e[0] == target.handles["child"] and e[1] == win32con.WM_LBUTTONUP for e in events)
    assert not driver.mouse_buttons


def test_scroll_uses_recorded_location_and_wheel_units(target):
    driver = BackgroundInputDriver(target.binding)
    driver.scroll(-2, 1, *target.point())
    events = target.events()
    wheel = [e for e in events if e[1] == win32con.WM_MOUSEWHEEL]
    assert wheel[0][0] == target.handles["child"]
    assert (wheel[0][2] >> 16) & 0xFFFF == (-240) & 0xFFFF
    assert any(e[1] == 0x020E for e in events)


def test_keyboard_stays_on_clicked_child_and_key_up_is_released(target):
    driver = BackgroundInputDriver(target.binding)
    driver.click(*target.point())
    driver.key_down("left")
    driver.key_down("a")
    driver.release_all()
    events = target.events()
    keys = [e for e in events if e[1] in (0x100, 0x101)]
    assert len(keys) == 4 and all(e[0] == target.handles["child"] for e in keys)
    assert all(e[3] & (1 << 31) for e in keys if e[1] == 0x101)


def test_unicode_text_without_clipboard_or_global_typing(target):
    driver = BackgroundInputDriver(target.binding)
    driver.click(*target.point(50, 135))
    driver.type_text("塔菲 test 😊")
    time.sleep(0.08)
    assert target.request("text") == "塔菲 test 😊"


def test_invalid_closed_and_minimized_targets_fail_without_fallback(target):
    bad = dict(target.binding, pid=-1)
    with pytest.raises(BackgroundError):
        BackgroundInputDriver(bad)
    driver = BackgroundInputDriver(target.binding)
    target.request("minimize")
    with pytest.raises(BackgroundError, match="最小化"):
        driver.begin_event({"type": "wait"})
    target.request("close")
    with pytest.raises(BackgroundError, match="关闭"):
        driver.begin_event({"type": "wait"})


def test_minimized_windows_remain_visible_in_binding_list(target):
    target.request("minimize")
    candidates = list_target_windows()
    row = next(item for item in candidates if item["hwnd"] == target.handles["root"])
    assert row["title"] == "Taffi disposable background test"
    assert "还原" in row["bind_error"]


def test_process_query_failure_shows_window_with_reason_instead_of_hiding_it(target):
    with patch("taffi_mouse.background.process_identity", return_value=("", "")):
        candidates = list_target_windows()
    row = next(item for item in candidates if item["hwnd"] == target.handles["root"])
    assert row["title"] == "Taffi disposable background test"
    assert "进程信息" in row["bind_error"]


def test_pointer_picker_binds_root_of_hovered_child_without_input(target):
    # Coordinates are read, never injected. A child surface maps to its app window.
    with patch("taffi_mouse.background.win32api.GetCursorPos", return_value=target.point()), \
         patch("taffi_mouse.background.win32gui.WindowFromPoint", return_value=target.handles["child"]), \
         patch("win32api.SetCursorPos", side_effect=AssertionError("global input used")):
        info = window_under_pointer()
    assert info["hwnd"] == target.handles["root"]
    assert info["pid"] == target.binding["pid"]


def test_outside_click_rejected_before_playback(target):
    driver = BackgroundInputDriver(target.binding)
    with pytest.raises(BackgroundError, match="第 1 步"):
        driver.preflight([{"type": "mouse", "action": "down", "x": -9999, "y": 0}])
    assert not target.events()


def test_new_recording_coordinate_frame_survives_window_relocation(target):
    frame = dict(target.binding)
    frame["process"] = os.path.basename(frame["process"])
    frame["origin"] = [1000, 800]
    event = {"type": "mouse", "action": "down", "x": 1040, "y": 840, "window": frame}
    driver = BackgroundInputDriver(target.binding)
    driver.begin_event(event)
    driver.click(event["x"], event["y"])
    assert any(e[0] == target.handles["child"] and e[1] == 0x201 for e in target.events())


def test_player_legacy_script_and_foreground_path_are_unchanged(target, tmp_path):
    db = Database(tmp_path / "test.db")
    repo = MacroRepository(db)
    macro = repo.create_macro("legacy regression")
    x, y = target.point()
    events = [{"type": "mouse", "action": "down", "button": "left", "x": x, "y": y, "time": 0},
              {"type": "mouse", "action": "up", "button": "left", "x": x, "y": y, "time": 0.05}]
    with patch("taffi_mouse.repository.SCRIPT_DIR", tmp_path / "scripts"):
        repo.save_events(macro.id, events)
    original = copy.deepcopy(events)
    player = Player(db, lambda _: None, lambda *_: None, lambda _: None, lambda: {})
    settings = {"input_backend": "background", "background_binding": target.binding, "countdown": 0,
                "playback_mode": "count", "playback_count": 2, "loop_interval": 0.01}
    with patch("pydirectinput.moveTo", side_effect=AssertionError("global input used")), \
         patch("pydirectinput.mouseDown", side_effect=AssertionError("global input used")), \
         patch("pydirectinput.mouseUp", side_effect=AssertionError("global input used")), \
         patch("taffi_mouse.player.is_corner_failsafe", return_value=False):
        player.start(macro, events, settings)
        player.thread.join(5)
        assert not player.thread.is_alive()
        assert player.loop_count == 2
        assert sum(e[1] == 0x201 for e in target.events()) == 2
    assert events == original and repo.load_events(macro.id) == original
    with patch("taffi_mouse.player.SafeInputDriver") as foreground, \
         patch("taffi_mouse.player.is_corner_failsafe", return_value=False):
        player.start(macro, events, {"countdown": 0, "anchor_guard": False})
        player.thread.join(5)
        foreground.return_value.mouse_down.assert_called_once()
        foreground.return_value.mouse_up.assert_called_once()
    db.close()
