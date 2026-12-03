from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Tuple

from pynput import keyboard as pynput_keyboard
from pynput import mouse as pynput_mouse

from .utils import key_name, read_clipboard_text
from .background import recorded_window
from .keycodes import keypad_from_hook


class Recorder:
    def __init__(
        self,
        on_event: Callable[[Dict[str, Any]], None],
        should_ignore_point: Callable[[int, int], bool],
        move_interval: Callable[[], float],
    ) -> None:
        self.on_event = on_event
        self.should_ignore_point = should_ignore_point
        self.move_interval = move_interval
        self.mouse_listener: Optional[pynput_mouse.Listener] = None
        self.keyboard_listener: Optional[pynput_keyboard.Listener] = None
        self.start_time = 0.0
        self.last_move: Tuple[int, int, float] = (0, 0, 0.0)
        self.pressed = set()
        self.suppressed_releases = set()
        self.running = False
        self.raw_key_events = deque()
        self.raw_pressed = {}

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.start_time = time.time()
        self.last_move = (0, 0, 0.0)
        self.pressed.clear()
        self.suppressed_releases.clear()
        self.raw_key_events.clear()
        self.raw_pressed.clear()
        self.mouse_listener = pynput_mouse.Listener(
            on_click=self._on_click,
            on_move=self._on_move,
            on_scroll=self._on_scroll,
        )
        self.keyboard_listener = pynput_keyboard.Listener(on_press=self._on_press, on_release=self._on_release,
                                                          win32_event_filter=self._keyboard_event_filter)
        self.mouse_listener.daemon = True
        self.keyboard_listener.daemon = True
        self.mouse_listener.start()
        self.keyboard_listener.start()
        logging.info("录制开始")

    def stop(self) -> None:
        self.running = False
        if self.mouse_listener:
            self.mouse_listener.stop()
            self.mouse_listener = None
        if self.keyboard_listener:
            self.keyboard_listener.stop()
            self.keyboard_listener = None
        self.pressed.clear()
        self.suppressed_releases.clear()
        self.raw_key_events.clear()
        self.raw_pressed.clear()
        logging.info("录制停止")

    def offset(self) -> float:
        return round(max(0.0, time.time() - self.start_time), 3)

    def push(self, event: Dict[str, Any]) -> None:
        if not self.running:
            return
        event["time"] = self.offset()
        context = recorded_window(event)
        if context:
            event["window"] = context
        self.on_event(event)

    def _on_click(self, x: int, y: int, button: Any, pressed: bool) -> None:
        if not self.running or self.should_ignore_point(int(x), int(y)):
            return
        self.push(
            {
                "type": "mouse",
                "action": "down" if pressed else "up",
                "button": str(button).split(".")[-1],
                "x": int(x),
                "y": int(y),
            }
        )

    def _on_move(self, x: int, y: int) -> None:
        if not self.running or self.should_ignore_point(int(x), int(y)):
            return
        lx, ly, lt = self.last_move
        now = time.time()
        if abs(x - lx) > 14 or abs(y - ly) > 14:
            if now - lt >= self.move_interval():
                self.last_move = (int(x), int(y), now)
                self.push({"type": "move", "x": int(x), "y": int(y)})

    def _on_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        if not self.running or self.should_ignore_point(int(x), int(y)):
            return
        self.push({"type": "scroll", "x": int(x), "y": int(y), "dx": int(dx), "dy": int(dy)})

    def _keyboard_event_filter(self, message: int, data: Any) -> bool:
        if self.running and message in (0x0100, 0x0101, 0x0104, 0x0105):
            pressed = message in (0x0100, 0x0104)
            identity = (int(data.scanCode), bool(int(data.flags) & 1))
            name = keypad_from_hook(int(data.vkCode), *identity)
            if pressed:
                if name:
                    self.raw_pressed.setdefault(identity, name)
                    name = self.raw_pressed[identity]
            else:
                name = self.raw_pressed.pop(identity, name)
            # Pynput preserves callback order but drops scan/extended info during
            # character translation. Pair hook metadata with those callbacks;
            # do not perform file/process queries inside the low-level hook.
            self.raw_key_events.append((pressed, name))
        return True  # Keep delivering the physical key to the target application.

    def _recorded_key_name(self, key: Any, pressed: bool) -> str:
        if self.raw_key_events:
            action, name = self.raw_key_events.popleft()
            if action == pressed:
                return name or key_name(key)
            self.raw_key_events.clear()
        return key_name(key)

    def _on_press(self, key: Any) -> None:
        if not self.running:
            return
        name = self._recorded_key_name(key, True)
        if not name or name == "esc" or name in self.pressed:
            return
        if name == "v" and "ctrl" in self.pressed:
            text = read_clipboard_text()
            if text:
                self.suppressed_releases.add(name)
                self.push({"type": "text", "text": text})
                return
        self.pressed.add(name)
        self.push({"type": "key", "action": "down", "key": name})

    def _on_release(self, key: Any) -> None:
        if not self.running:
            return
        name = self._recorded_key_name(key, False)
        if not name or name == "esc":
            return
        if name in self.suppressed_releases:
            self.suppressed_releases.discard(name)
            return
        self.pressed.discard(name)
        self.push({"type": "key", "action": "up", "key": name})
