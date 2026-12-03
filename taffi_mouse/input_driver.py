from __future__ import annotations

import logging
import threading
import ctypes
from typing import Optional, Set

import pydirectinput
import pyautogui

from .utils import read_clipboard_text, write_clipboard_text
from .keycodes import canonical_key_name, KEYPAD_KEYS

pyautogui.FAILSAFE = True
pydirectinput.FAILSAFE = True
pyautogui.PAUSE = 0.015
pydirectinput.PAUSE = 0.015


KEY_MAP = {
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "shift_l": "shift",
    "shift_r": "shift",
    "alt_l": "alt",
    "alt_r": "alt",
    "cmd": "win",
    "cmd_l": "win",
    "cmd_r": "win",
    "esc": "esc",
    "return": "enter",
    "page_up": "pageup",
    "page_down": "pagedown",
    "caps_lock": "capslock",
}

CONTROL_CHAR_KEYS = {chr(index): chr(ord("a") + index - 1) for index in range(1, 27)}
SHIFTED_CHAR_KEYS = {
    "~": "`",
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "-",
    "+": "=",
    "{": "[",
    "}": "]",
    "|": "\\",
    ":": ";",
    '"': "'",
    "<": ",",
    ">": ".",
    "?": "/",
}


class SafeInputDriver:
    def __init__(self, stop_event: Optional[threading.Event] = None) -> None:
        self.pressed_keys: Set[str] = set()
        self.mouse_buttons: Set[str] = set()
        self.stop_event = stop_event or threading.Event()
        self.lock = threading.RLock()

    def map_key(self, key: str) -> Optional[str]:
        raw = str(key)
        keypad = canonical_key_name(raw)
        if keypad in KEYPAD_KEYS:
            return keypad
        if raw in CONTROL_CHAR_KEYS:
            raw = CONTROL_CHAR_KEYS[raw]
        if len(raw) == 1 and raw.isalpha():
            raw = raw.lower()
        raw = SHIFTED_CHAR_KEYS.get(raw, raw)
        mapped = KEY_MAP.get(raw.lower(), raw.lower())
        if mapped not in pydirectinput.KEYBOARD_MAPPING:
            logging.warning("跳过不支持的按键: %r", key)
            return None
        return mapped

    @staticmethod
    def _send_keypad(key: str, pressed: bool) -> None:
        spec = KEYPAD_KEYS[key]
        if pressed:
            pydirectinput.failSafeCheck()
        flags = pydirectinput.KEYEVENTF_SCANCODE
        if spec.extended:
            flags |= pydirectinput.KEYEVENTF_EXTENDEDKEY
        if not pressed:
            flags |= pydirectinput.KEYEVENTF_KEYUP
        extra = ctypes.c_ulong(0)
        union = pydirectinput.Input_I()
        union.ki = pydirectinput.KeyBdInput(0, spec.scan, flags, 0, ctypes.pointer(extra))
        event = pydirectinput.Input(ctypes.c_ulong(1), union)
        if pydirectinput.SendInput(1, ctypes.pointer(event), ctypes.sizeof(event)) != 1:
            raise RuntimeError("小键盘输入发送失败，请检查目标程序与塔菲是否具有相同权限。")

    def release_all(self) -> None:
        with self.lock:
            # Cleanup must still send key-up/button-up at a corner. Calling the
            # undecorated release functions avoids their pre-input failsafe check.
            for key in list(self.pressed_keys):
                try:
                    mapped = self.map_key(key)
                    if mapped in KEYPAD_KEYS:
                        self._send_keypad(mapped, False)
                    else:
                        pydirectinput.keyUp.__wrapped__(mapped, _pause=False)
                except Exception as exc:
                    logging.debug("释放按键失败: %s %s", key, exc)
            self.pressed_keys.clear()
            for button in list(self.mouse_buttons):
                try:
                    pydirectinput.mouseUp.__wrapped__(button=button, _pause=False)
                except Exception as exc:
                    logging.debug("释放鼠标失败: %s %s", button, exc)
            self.mouse_buttons.clear()

    def move_to(self, x: int, y: int) -> None:
        with self.lock:
            if not self.stop_event.is_set():
                pydirectinput.moveTo(int(x), int(y), duration=0.01)

    def mouse_down(self, x: int, y: int, button: str = "left") -> None:
        with self.lock:
            self.move_to(x, y)
            if not self.stop_event.is_set():
                pydirectinput.mouseDown(button=button)
                self.mouse_buttons.add(button)

    def mouse_up(self, x: int, y: int, button: str = "left") -> None:
        with self.lock:
            self.move_to(x, y)
            if not self.stop_event.is_set():
                pydirectinput.mouseUp(button=button)
                self.mouse_buttons.discard(button)

    def click(self, x: int, y: int, button: str = "left") -> None:
        self.mouse_down(x, y, button)
        self.mouse_up(x, y, button)

    def scroll(self, dy: int) -> None:
        with self.lock:
            if not self.stop_event.is_set():
                pydirectinput.scroll(int(dy))

    def type_text(self, text: str) -> None:
        if not text or self.stop_event.is_set():
            return
        old_text = read_clipboard_text()
        self.release_all()
        if self.stop_event.is_set():
            return
        if write_clipboard_text(text):
            try:
                self.key_down("ctrl")
                self.key_down("v")
                self.key_up("v")
                self.key_up("ctrl")
                self.stop_event.wait(0.08)
            finally:
                self.release_all()
                if old_text is not None:
                    write_clipboard_text(old_text)
            return
        for char in str(text):
            with self.lock:
                if self.stop_event.is_set():
                    return
                pyautogui.write(char, _pause=False)
            if self.stop_event.wait(0.005):
                return

    def key_down(self, key: str) -> None:
        with self.lock:
            mapped = self.map_key(key)
            if mapped and not self.stop_event.is_set():
                if mapped in KEYPAD_KEYS:
                    self._send_keypad(mapped, True)
                else:
                    pydirectinput.keyDown(mapped)
                self.pressed_keys.add(key)

    def key_up(self, key: str) -> None:
        with self.lock:
            mapped = self.map_key(key)
            if mapped and not self.stop_event.is_set():
                if mapped in KEYPAD_KEYS:
                    self._send_keypad(mapped, False)
                else:
                    pydirectinput.keyUp(mapped)
                self.pressed_keys.discard(key)
