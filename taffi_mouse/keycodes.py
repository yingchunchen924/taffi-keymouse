"""Stable Windows keypad names and physical scan codes shared by record/playback."""
from __future__ import annotations

from typing import Any, Dict, NamedTuple, Optional


class KeypadKey(NamedTuple):
    vk: int
    scan: int
    extended: bool = False


DIGIT_SCANS = (0x52, 0x4F, 0x50, 0x51, 0x4B, 0x4C, 0x4D, 0x47, 0x48, 0x49)
KEYPAD_KEYS: Dict[str, KeypadKey] = {
    **{f"num{i}": KeypadKey(0x60 + i, scan) for i, scan in enumerate(DIGIT_SCANS)},
    "multiply": KeypadKey(0x6A, 0x37),
    "add": KeypadKey(0x6B, 0x4E),
    "separator": KeypadKey(0x6C, 0x7E),
    "subtract": KeypadKey(0x6D, 0x4A),
    "decimal": KeypadKey(0x6E, 0x53),
    "divide": KeypadKey(0x6F, 0x35, True),
    "num_enter": KeypadKey(0x0D, 0x1C, True),
    "numlock": KeypadKey(0x90, 0x45, True),
    # Num Lock off: preserve the same physical keys and their navigation VKs.
    "num_insert": KeypadKey(0x2D, 0x52),
    "num_end": KeypadKey(0x23, 0x4F),
    "num_down": KeypadKey(0x28, 0x50),
    "num_pagedown": KeypadKey(0x22, 0x51),
    "num_left": KeypadKey(0x25, 0x4B),
    "num_clear": KeypadKey(0x0C, 0x4C),
    "num_right": KeypadKey(0x27, 0x4D),
    "num_home": KeypadKey(0x24, 0x47),
    "num_up": KeypadKey(0x26, 0x48),
    "num_pageup": KeypadKey(0x21, 0x49),
    "num_delete": KeypadKey(0x2E, 0x53),
}

_NUMPAD_VKS = {spec.vk: name for name, spec in KEYPAD_KEYS.items() if 0x60 <= spec.vk <= 0x6F}
_NAVIGATION = {(spec.vk, spec.scan): name for name, spec in KEYPAD_KEYS.items() if name.startswith("num_") and name != "num_enter"}
_ALIASES = {f"numpad{i}": f"num{i}" for i in range(10)}
_ALIASES.update({"numpad_enter": "num_enter", "num_enter": "num_enter", "num_lock": "numlock"})


def canonical_key_name(key: str) -> str:
    name = str(key).lower()
    if name.startswith("<") and name.endswith(">") and name[1:-1].isdigit():
        # Pynput's old fallback names, e.g. <96>, are still playable.
        return _NUMPAD_VKS.get(int(name[1:-1]), name)
    return _ALIASES.get(name, name)


def keypad_from_hook(vk: int, scan: int, extended: bool) -> Optional[str]:
    if vk in _NUMPAD_VKS:
        return _NUMPAD_VKS[vk]
    if vk == 0x0D and scan == 0x1C and extended:
        return "num_enter"
    if vk == 0x90:
        return "numlock"
    if not extended:
        return _NAVIGATION.get((vk, scan))
    return None


def keypad_from_key(key: Any) -> Optional[str]:
    value = getattr(key, "value", key)
    vk = getattr(value, "vk", None)
    if vk is None:
        return None
    return keypad_from_hook(int(vk), int(getattr(value, "_scan", 0) or 0),
                            bool(int(getattr(value, "_flags", 0) or 0) & 1))


def key_display_name(key: str) -> str:
    name = canonical_key_name(key)
    if name not in KEYPAD_KEYS:
        return str(key)
    labels = {"multiply": "×", "add": "+", "separator": "分隔键", "subtract": "−", "decimal": ".",
              "divide": "÷", "num_enter": "Enter", "numlock": "Num Lock",
              "num_insert": "0 / Insert", "num_end": "1 / End", "num_down": "2 / ↓",
              "num_pagedown": "3 / Page Down", "num_left": "4 / ←", "num_clear": "5 / Clear",
              "num_right": "6 / →", "num_home": "7 / Home", "num_up": "8 / ↑",
              "num_pageup": "9 / Page Up", "num_delete": ". / Delete"}
    return f"小键盘 {labels.get(name, name[3:])}"
