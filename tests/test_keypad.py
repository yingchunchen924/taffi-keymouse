import ctypes
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pydirectinput
import pytest
from pynput import keyboard

from test_background import target
from taffi_mouse.background import BackgroundInputDriver
from taffi_mouse.database import Database
from taffi_mouse.input_driver import SafeInputDriver
from taffi_mouse.player import Player
from taffi_mouse.recorder import Recorder
from taffi_mouse.repository import MacroRepository
from taffi_mouse.utils import event_summary, key_name


KEYPAD_CASES = [
    ("num0", 0x60, 0x52, False), ("num1", 0x61, 0x4F, False),
    ("num2", 0x62, 0x50, False), ("num3", 0x63, 0x51, False),
    ("num4", 0x64, 0x4B, False), ("num5", 0x65, 0x4C, False),
    ("num6", 0x66, 0x4D, False), ("num7", 0x67, 0x47, False),
    ("num8", 0x68, 0x48, False), ("num9", 0x69, 0x49, False),
    ("multiply", 0x6A, 0x37, False), ("add", 0x6B, 0x4E, False),
    ("subtract", 0x6D, 0x4A, False), ("decimal", 0x6E, 0x53, False),
    ("divide", 0x6F, 0x35, True), ("num_enter", 0x0D, 0x1C, True),
    ("numlock", 0x90, 0x45, True),
    ("num_insert", 0x2D, 0x52, False), ("num_end", 0x23, 0x4F, False),
    ("num_down", 0x28, 0x50, False), ("num_pagedown", 0x22, 0x51, False),
    ("num_left", 0x25, 0x4B, False), ("num_clear", 0x0C, 0x4C, False),
    ("num_right", 0x27, 0x4D, False), ("num_home", 0x24, 0x47, False),
    ("num_up", 0x26, 0x48, False), ("num_pageup", 0x21, 0x49, False),
    ("num_delete", 0x2E, 0x53, False),
]


def raw_key(vk, scan, extended=False, up=False):
    return SimpleNamespace(vkCode=vk, scanCode=scan, flags=(1 if extended else 0) | (0x80 if up else 0))


@pytest.mark.parametrize("name,vk,scan,extended", KEYPAD_CASES)
def test_raw_keypad_is_recorded_even_when_character_translation_fails(name, vk, scan, extended):
    events = []
    recorder = Recorder(events.append, lambda *_: False, lambda: 0.05)
    recorder.running = True
    with patch("taffi_mouse.recorder.recorded_window", return_value=None):
        assert recorder._keyboard_event_filter(0x100, raw_key(vk, scan, extended)) is True
        recorder._on_press(None)
        assert recorder._keyboard_event_filter(0x101, raw_key(vk, scan, extended, up=True)) is True
        recorder._on_release(None)
    assert [(event["action"], event["key"]) for event in events] == [("down", name), ("up", name)]
    assert not recorder.pressed and not recorder.raw_key_events
    assert "小键盘" in event_summary(0, events[0])


def test_recording_distinguishes_number_row_and_two_enter_keys():
    events = []
    recorder = Recorder(events.append, lambda *_: False, lambda: 0.05)
    recorder.running = True
    inputs = [(0x31, 0x02, False, keyboard.KeyCode.from_vk(0x31, char="1")),
              (0x61, 0x4F, False, keyboard.KeyCode.from_vk(0x61, char="1")),
              (0x0D, 0x1C, False, keyboard.Key.enter),
              (0x0D, 0x1C, True, keyboard.Key.enter)]
    with patch("taffi_mouse.recorder.recorded_window", return_value=None):
        for vk, scan, extended, key in inputs:
            for msg, callback in ((0x100, recorder._on_press), (0x101, recorder._on_release)):
                recorder._keyboard_event_filter(msg, raw_key(vk, scan, extended))
                callback(key)
    assert [event["key"] for event in events[::2]] == ["1", "num1", "enter", "num_enter"]


def test_keypad_release_matches_press_when_numlock_changes_while_key_is_held():
    events = []
    recorder = Recorder(events.append, lambda *_: False, lambda: 0.05)
    recorder.running = True
    with patch("taffi_mouse.recorder.recorded_window", return_value=None):
        recorder._keyboard_event_filter(0x100, raw_key(0x61, 0x4F))
        recorder._on_press(None)
        recorder._keyboard_event_filter(0x101, raw_key(0x23, 0x4F, up=True))
        recorder._on_release(None)
    assert [event["key"] for event in events] == ["num1", "num1"]
    assert not recorder.pressed


@pytest.mark.parametrize("digit", list(range(10)))
def test_keycode_fallback_uses_vk_before_character(digit):
    assert key_name(keyboard.KeyCode.from_vk(0x60 + digit, char=str(digit))) == f"num{digit}"
    assert key_name(keyboard.KeyCode.from_vk(0x60 + digit)) == f"num{digit}"
    assert key_name(keyboard.KeyCode.from_vk(0x30 + digit, char=str(digit))) == str(digit)


@pytest.mark.parametrize("name,vk,scan,extended", KEYPAD_CASES)
def test_foreground_keypad_uses_physical_scan_and_correct_extended_flag(name, vk, scan, extended):
    sent = []

    def send_input(count, pointer, size):
        assert count == 1 and size == ctypes.sizeof(pydirectinput.Input)
        event = pointer.contents
        sent.append((event.type, event.ii.ki.wVk, event.ii.ki.wScan, event.ii.ki.dwFlags))
        return 1

    driver = SafeInputDriver()
    with patch("pydirectinput.SendInput", side_effect=send_input), patch("pydirectinput.failSafeCheck"):
        driver.key_down(name)
        driver.key_up(name)
    flags = 0x08 | (0x01 if extended else 0)
    assert sent == [(1, 0, scan, flags), (1, 0, scan, flags | 0x02)]
    assert not driver.pressed_keys


def test_keypad_is_released_on_emergency_without_failsafe_or_additional_press():
    driver = SafeInputDriver()
    sent = []
    with patch("pydirectinput.SendInput", side_effect=lambda _, event, __: sent.append(event.contents.ii.ki.dwFlags) or 1), \
         patch("pydirectinput.failSafeCheck") as failsafe:
        driver.key_down("num_enter")
        driver.stop_event.set()
        driver.release_all()
        driver.key_down("num1")
    assert sent == [0x09, 0x0B]
    assert failsafe.call_count == 1
    assert not driver.pressed_keys


def test_background_keypad_messages_keep_vk_scan_and_extended_key_identity(target):
    driver = BackgroundInputDriver(target.binding)
    driver.click(*target.point())
    for name, *_ in KEYPAD_CASES:
        driver.key_down(name)
        driver.key_up(name)
    delivered = [event for event in target.events() if event[1] in (0x100, 0x101)]
    assert len(delivered) == len(KEYPAD_CASES) * 2
    for (name, vk, scan, extended), down, up in zip(KEYPAD_CASES, delivered[::2], delivered[1::2]):
        assert down[0] == up[0] == target.handles["child"], name
        assert down[2] == up[2] == vk, name
        assert ((down[3] >> 16) & 0xFF) == ((up[3] >> 16) & 0xFF) == scan, name
        assert bool(down[3] & 1 << 24) == bool(up[3] & 1 << 24) == extended, name
        assert up[3] & 1 << 31, name


def test_legacy_vk_names_are_playable_and_plain_digits_stay_on_number_row(target):
    foreground = SafeInputDriver()
    driver = BackgroundInputDriver(target.binding)
    for digit in range(10):
        assert foreground.map_key(f"<{0x60 + digit}>") == f"num{digit}"
        assert driver.virtual_key(f"<{0x60 + digit}>") == 0x60 + digit
        assert driver.virtual_key(str(digit)) == ord(str(digit))
        assert foreground.map_key(str(digit)) == str(digit)


def test_recorded_keypad_roundtrip_through_database_export_and_player(target, tmp_path):
    events = []
    recorder = Recorder(events.append, lambda *_: False, lambda: 0.05)
    recorder.running = True
    with patch("taffi_mouse.recorder.recorded_window", return_value=None):
        for vk, scan, extended in ((0x62, 0x50, False), (0x6B, 0x4E, False), (0x0D, 0x1C, True)):
            recorder._keyboard_event_filter(0x100, raw_key(vk, scan, extended))
            recorder._on_press(None)
            recorder._keyboard_event_filter(0x101, raw_key(vk, scan, extended))
            recorder._on_release(None)
    for index, event in enumerate(events):
        event["time"] = index * 0.015
    db = Database(tmp_path / "keypad.db")
    repo = MacroRepository(db)
    macro = repo.create_macro("keypad export test")
    try:
        with patch("taffi_mouse.repository.SCRIPT_DIR", tmp_path / "scripts"):
            repo.save_events(macro.id, events)
            snapshot = repo.write_json_snapshot(macro.id)
        assert json.loads(snapshot.read_text(encoding="utf-8"))["events"] == events
        assert repo.load_events(macro.id) == events
        player = Player(db, lambda _: None, lambda *_: None, lambda _: None, lambda: {})
        with patch("taffi_mouse.player.is_corner_failsafe", return_value=False):
            player.start(macro, repo.load_events(macro.id), {"input_backend": "background",
                         "background_binding": target.binding, "countdown": 0})
            player.thread.join(3)
            assert not player.thread.is_alive() and not player.failure_message
        delivered = [event for event in target.events() if event[1] == 0x100]
        assert [event[2] for event in delivered] == [0x62, 0x6B, 0x0D]
        assert delivered[-1][3] & 1 << 24
    finally:
        db.close()
