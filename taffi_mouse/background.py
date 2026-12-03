"""Window-message playback. This module never injects system input or activates a window."""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

import win32api
import win32con
import win32gui
import win32process
import win32timezone  # GetProcessTimes imports this dynamically; keep it in frozen builds.

from .keycodes import canonical_key_name, KEYPAD_KEYS


class BackgroundError(RuntimeError):
    pass


class BackgroundBindingError(BackgroundError):
    """The bound window is no longer the same live window."""


def root_window(hwnd: int) -> int:
    user = ctypes.WinDLL("user32", use_last_error=True)
    ancestor = user.GetAncestor
    ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    ancestor.restype = wintypes.HWND
    return int(ancestor(int(hwnd), 2) or 0)


def process_identity(pid: int) -> Tuple[str, str]:
    """The creation time prevents a persisted handle/PID from targeting a later process."""
    handle = None
    try:
        handle = win32api.OpenProcess(0x1000, False, pid)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.QueryFullProcessImageNameW
        query.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.BOOL
        size = wintypes.DWORD(32768)
        name = ctypes.create_unicode_buffer(size.value)
        path = name.value if query(int(handle), 0, name, ctypes.byref(size)) else ""
        times = win32process.GetProcessTimes(handle)
        return path, str(times["CreationTime"])
    except Exception:
        logging.debug("读取进程身份失败: pid=%s", pid, exc_info=True)
        return "", ""
    finally:
        if handle is not None:
            handle.Close()


def snapshot_window(hwnd: int) -> Dict[str, Any]:
    root = root_window(hwnd)
    if not root or not win32gui.IsWindow(root):
        raise BackgroundBindingError("目标窗口未打开或已经关闭，请先打开目标软件，再重新绑定。")
    _, pid = win32process.GetWindowThreadProcessId(root)
    if pid == os.getpid():
        raise BackgroundError("请选择要操作的软件窗口，不要绑定塔菲键鼠本身。")
    if win32gui.IsIconic(root):
        raise BackgroundError("请先还原目标窗口再绑定；绑定时需要读取窗口内坐标。")
    left, top = win32gui.ClientToScreen(root, (0, 0))
    _, _, width, height = win32gui.GetClientRect(root)
    if width <= 0 or height <= 0:
        raise BackgroundError("目标窗口没有可用的内容区域。")
    path, created = process_identity(pid)
    if not created:
        raise BackgroundError("无法读取目标进程信息。若目标以管理员身份运行，请以同样权限启动塔菲键鼠。")
    return {
        "hwnd": root, "pid": pid, "created": created, "process": path,
        "title": win32gui.GetWindowText(root), "class": win32gui.GetClassName(root),
        "origin": [left, top], "size": [width, height],
    }


def refresh_window_geometry(binding: Dict[str, Any], hwnd: int) -> Dict[str, Any]:
    left, top = win32gui.ClientToScreen(hwnd, (0, 0))
    _, _, width, height = win32gui.GetClientRect(hwnd)
    if width <= 0 or height <= 0:
        raise BackgroundError("目标窗口没有可用的内容区域。")
    refreshed = dict(binding)
    refreshed.update({"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd),
                      "origin": [left, top], "size": [width, height]})
    return refreshed


def rehydrate_binding(binding: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the same live window and preserve the coordinate frame chosen when binding."""
    hwnd = int(binding.get("hwnd", 0) or 0)
    try:
        if not hwnd or not win32gui.IsWindow(hwnd):
            raise BackgroundBindingError("目标窗口未打开或已经关闭，请先打开目标软件，再重新绑定。")
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        path, created = process_identity(pid)
        if (pid != binding.get("pid") or not created or created != binding.get("created")
                or path.lower() != str(binding.get("process", "")).lower()
                or win32gui.GetClassName(hwnd) != binding.get("class")):
            raise BackgroundBindingError("绑定的目标窗口已失效或目标程序已重启，请重新绑定。")
        refreshed = dict(binding)
        refreshed["title"] = win32gui.GetWindowText(hwnd)
        return refreshed
    except BackgroundBindingError:
        raise
    except Exception as exc:
        raise BackgroundBindingError("无法访问目标窗口，请确认目标已打开并重新绑定。") from exc


class WindowBindingSession:
    """One in-memory target per app launch; no database or per-script handles."""

    def __init__(self) -> None:
        self.binding: Optional[Dict[str, Any]] = None
        self.invalid_reason = ""

    def bind(self, info: Dict[str, Any]) -> None:
        self.binding = rehydrate_binding(info)
        self.invalid_reason = ""

    def clear(self, reason: str = "") -> None:
        self.binding = None
        self.invalid_reason = reason

    def current(self) -> Optional[Dict[str, Any]]:
        return dict(self.binding) if self.binding is not None else None

    def require(self) -> Dict[str, Any]:
        if self.binding is None:
            raise BackgroundBindingError(self.invalid_reason or "本次启动尚未绑定目标窗口，请打开目标软件并点击“绑定目标窗口”。")
        try:
            self.binding = rehydrate_binding(self.binding)
        except BackgroundBindingError as exc:
            self.clear(str(exc))
            raise
        return dict(self.binding)


def list_target_windows() -> List[Dict[str, Any]]:
    """List first, validate on binding. A readable title must not disappear on validation errors."""
    result: List[Dict[str, Any]] = []

    def visit(hwnd: int, _: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd)
            if not title:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == os.getpid() or win32gui.GetClassName(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd"):
                return True
            info: Dict[str, Any] = {
                "hwnd": hwnd, "pid": pid, "title": title,
                "class": win32gui.GetClassName(hwnd), "process": "", "bind_error": "",
            }
            try:
                info.update(snapshot_window(hwnd))
            except Exception as exc:
                info["bind_error"] = str(exc)
                path, _ = process_identity(pid)
                info["process"] = path
            result.append(info)
        except Exception:
            logging.debug("读取候选窗口失败: hwnd=%s", hwnd, exc_info=True)
        return True

    win32gui.EnumWindows(visit, None)
    return result


def window_under_pointer() -> Dict[str, Any]:
    """Read the hovered window without moving the cursor or activating anything."""
    return snapshot_window(win32gui.WindowFromPoint(win32api.GetCursorPos()))


def write_binding_diagnostics(path: str) -> None:
    """Read-only runtime check for source and PyInstaller builds; does not load the user's database."""
    import json
    import sys
    from pathlib import Path

    from . import APP_VERSION

    process, created = process_identity(os.getpid())
    report: Dict[str, Any] = {
        "version": APP_VERSION, "frozen": bool(getattr(sys, "frozen", False)),
        "process_identity_ok": bool(process and created), "timezone_dependency": win32timezone.__name__,
        "keypad": {name: {"vk": spec.vk, "scan": spec.scan, "extended": spec.extended}
                   for name, spec in KEYPAD_KEYS.items()},
        "windows": [], "error": "",
    }
    try:
        report["windows"] = list_target_windows()
    except Exception as exc:
        report["error"] = str(exc)
    Path(path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


_RECORDING_CACHE: Dict[Tuple[int, int], Dict[str, Any]] = {}


def recorded_window(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Record a coordinate frame alongside new events, leaving old events untouched."""
    try:
        if "x" in event and "y" in event:
            hwnd = win32gui.WindowFromPoint((int(event["x"]), int(event["y"])))
        else:
            hwnd = win32gui.GetForegroundWindow()
        root = root_window(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(root)
        key = (root, pid)
        cached = _RECORDING_CACHE.get(key)
        if (cached and win32gui.IsWindow(root)
                and win32gui.GetClassName(root) == cached["class"]):
            return refresh_window_geometry(cached, root)
        info = snapshot_window(root)
        frame = {name: info[name] for name in ("hwnd", "pid", "class", "origin", "size")}
        frame["process"] = os.path.basename(info["process"])
        _RECORDING_CACHE[key] = frame
        return frame
    except Exception:
        return None


def pack_point(x: int, y: int) -> int:
    if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
        raise BackgroundError("后台坐标超出 Windows 消息范围。")
    return (x & 0xFFFF) | ((y & 0xFFFF) << 16)


BUTTONS = {
    "left": (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON),
    "right": (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON),
    "middle": (win32con.WM_MBUTTONDOWN, win32con.WM_MBUTTONUP, win32con.MK_MBUTTON),
    "x1": (0x020B, 0x020C, 0x0020),
    "x2": (0x020B, 0x020C, 0x0040),
}

VK_KEYS = {
    "backspace": 8, "tab": 9, "enter": 13, "return": 13, "shift": 16,
    "shift_l": 160, "shift_r": 161, "ctrl": 17, "ctrl_l": 162, "ctrl_r": 163,
    "alt": 18, "alt_l": 164, "alt_r": 165, "pause": 19, "capslock": 20,
    "caps_lock": 20, "esc": 27, "escape": 27, "space": 32,
    "pageup": 33, "page_up": 33, "pagedown": 34, "page_down": 34,
    "end": 35, "home": 36, "left": 37, "up": 38, "right": 39, "down": 40,
    "print_screen": 44, "printscreen": 44, "insert": 45, "delete": 46,
    "win": 91, "cmd": 91, "cmd_l": 91, "cmd_r": 92, "menu": 93,
    "numlock": 144, "num_lock": 144, "scrolllock": 145, "scroll_lock": 145,
    "decimal": 110, "add": 107, "subtract": 109, "multiply": 106, "divide": 111,
}
VK_KEYS.update({f"f{i}": 111 + i for i in range(1, 25)})
VK_KEYS.update({f"num{i}": 96 + i for i in range(10)})
EXTENDED = {33, 34, 35, 36, 37, 38, 39, 40, 45, 46, 91, 92, 111, 163, 165}


class BackgroundInputDriver:
    background = True

    def __init__(self, binding: Dict[str, Any], stop_event: Optional[threading.Event] = None) -> None:
        self.binding = rehydrate_binding(dict(binding))
        self.hwnd = int(self.binding.get("hwnd", 0))
        self.stop_event = stop_event or threading.Event()
        self.lock = threading.RLock()
        self.pressed_keys: Dict[str, Tuple[int, int, bool]] = {}
        self.mouse_buttons: Dict[str, int] = {}
        self.frame = self.binding
        self.last_point: Tuple[int, int] = (0, 0)
        self.keyboard_target = self.hwnd
        self.last_target = self.hwnd
        self.last_click: Dict[str, Tuple[float, int, Tuple[int, int]]] = {}
        self.validate()

    def validate(self, availability: bool = True) -> None:
        try:
            if not win32gui.IsWindow(self.hwnd):
                raise BackgroundBindingError("绑定的窗口已关闭，请打开目标软件并重新绑定。")
            _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
            if pid != self.binding.get("pid") or win32gui.GetClassName(self.hwnd) != self.binding.get("class"):
                raise BackgroundBindingError("绑定窗口已失效，请重新绑定。")
            _, created = process_identity(pid)
            if not created or created != self.binding.get("created"):
                raise BackgroundBindingError("目标程序已经重启，请重新绑定窗口。")
            if availability and not win32gui.IsWindowEnabled(self.hwnd):
                raise BackgroundError("目标窗口被弹窗阻止，请先处理弹窗再继续。")
            if availability and win32gui.IsIconic(self.hwnd):
                raise BackgroundError("目标窗口已最小化。请还原后运行；窗口可以被其他窗口遮挡。")
        except win32gui.error as exc:
            raise BackgroundBindingError(f"无法访问目标窗口，请重新绑定：{exc}") from exc

    def begin_event(self, event: Dict[str, Any]) -> bool:
        self.validate()
        frame = event.get("window")
        self.frame = frame if isinstance(frame, dict) and frame.get("origin") and frame.get("size") else self.binding
        if self.frame is not self.binding:
            recorded_process = str(self.frame.get("process", "")).lower()
            target_process = os.path.basename(str(self.binding.get("process", ""))).lower()
            if recorded_process and target_process and recorded_process != target_process:
                if event.get("type") == "move":
                    return False
                raise BackgroundError("此步骤录自其他程序。单个后台脚本只能操作一个绑定窗口，请拆分脚本或使用前台模式。")
        if event.get("type") in ("move", "mouse", "scroll") and "x" in event:
            point = self.map_point(int(event["x"]), int(event.get("y", 0)))
            width, height = self.client_size()
            if event.get("type") != "move" and not (0 <= point[0] < width and 0 <= point[1] < height):
                raise BackgroundError("脚本点击或滚轮坐标落在目标窗口外。请将窗口放回录制时的位置后重新绑定。")
        return True

    def preflight(self, events: List[Dict[str, Any]], scale_x: float = 1.0, scale_y: float = 1.0) -> None:
        sources = set()
        for index, event in enumerate(events, 1):
            if event.get("type") in ("wait", "note", "verify", "image_click"):
                continue
            try:
                checked_event = dict(event)
                frame = event.get("window")
                if not (isinstance(frame, dict) and frame.get("origin") and frame.get("size")) and "x" in checked_event:
                    checked_event["x"] = int(float(checked_event["x"]) * scale_x)
                    checked_event["y"] = int(float(checked_event.get("y", 0)) * scale_y)
                if not self.begin_event(checked_event):
                    continue
                if event.get("type") == "key":
                    self.virtual_key(str(event.get("key", "")))
                if event.get("type") == "mouse" and event.get("button", "left") not in BUTTONS:
                    raise BackgroundError("不支持的鼠标按钮。")
                frame = event.get("window", {})
                if event.get("type") != "move" and frame.get("hwnd"):
                    sources.add((frame.get("pid"), frame["hwnd"]))
                if len(sources) > 1:
                    raise BackgroundError("脚本包含多个窗口的操作，请拆分脚本或切换前台模式。")
            except BackgroundBindingError:
                raise
            except BackgroundError as exc:
                raise BackgroundError(f"第 {index} 步：{exc}") from exc

    def client_size(self) -> Tuple[int, int]:
        _, _, width, height = win32gui.GetClientRect(self.hwnd)
        if width <= 0 or height <= 0:
            raise BackgroundError("目标窗口内容区域不可用。")
        return width, height

    def map_point(self, x: int, y: int) -> Tuple[int, int]:
        width, height = self.client_size()
        ox, oy = self.frame["origin"]
        old_w, old_h = self.frame["size"]
        return round((x - ox) * width / max(1, old_w)), round((y - oy) * height / max(1, old_h))

    def _belongs(self, hwnd: int) -> bool:
        return bool(hwnd and win32gui.IsWindow(hwnd) and (hwnd == self.hwnd or win32gui.IsChild(self.hwnd, hwnd)))

    def _target_at(self, point: Tuple[int, int]) -> int:
        """Hit-test inside the bound hierarchy, even when another app covers it."""
        target = self.hwnd
        screen = win32gui.ClientToScreen(self.hwnd, point)
        for _ in range(32):
            local = win32gui.ScreenToClient(target, screen)
            child = win32gui.ChildWindowFromPointEx(target, local, 0x0001 | 0x0002 | 0x0004)
            if not child or child == target or not self._belongs(child):
                break
            target = child
        return target

    def _post(self, target: int, message: int, wparam: int = 0, lparam: int = 0, cleanup: bool = False) -> None:
        if self.stop_event.is_set() and not cleanup:
            return
        if cleanup:
            self.validate(availability=False)
        if not self._belongs(target):
            raise BackgroundError("接收消息的控件已关闭，请重新绑定窗口。")
        try:
            win32gui.PostMessage(target, message, wparam, lparam)
        except Exception as exc:
            raise BackgroundError("后台消息发送失败。请检查目标权限，或目标是否支持窗口消息。") from exc

    def _mask(self) -> int:
        mask = 0
        for button in self.mouse_buttons:
            mask |= BUTTONS[button][2]
        names = set(self.pressed_keys)
        if names & {"ctrl", "ctrl_l", "ctrl_r"}:
            mask |= win32con.MK_CONTROL
        if names & {"shift", "shift_l", "shift_r"}:
            mask |= win32con.MK_SHIFT
        return mask

    def _button_message(self, button: str, down: bool, point: Tuple[int, int], cleanup: bool = False) -> None:
        if button not in BUTTONS:
            raise BackgroundError(f"后台模式暂不支持鼠标按钮：{button}")
        if down:
            target = next(iter(self.mouse_buttons.values())) if self.mouse_buttons else self._target_at(point)
        else:
            target = self.mouse_buttons.get(button) or self._target_at(point)
        local = win32gui.ScreenToClient(target, win32gui.ClientToScreen(self.hwnd, point))
        if not cleanup:
            self._post(target, win32con.WM_MOUSEMOVE, self._mask(), pack_point(*local))
        if down:
            self.mouse_buttons[button] = target
            self.keyboard_target = target
        else:
            self.mouse_buttons.pop(button, None)
        mask = self._mask()
        if button in ("x1", "x2"):
            mask |= (1 if button == "x1" else 2) << 16
        message = BUTTONS[button][0 if down else 1]
        if down:
            now = time.monotonic()
            previous = self.last_click.get(button)
            if (previous and previous[1] == target and now - previous[0] <= win32gui.GetDoubleClickTime() / 1000
                    and abs(previous[2][0] - point[0]) <= win32api.GetSystemMetrics(36) // 2
                    and abs(previous[2][1] - point[1]) <= win32api.GetSystemMetrics(37) // 2
                    and win32gui.GetClassLong(target, win32con.GCL_STYLE) & win32con.CS_DBLCLKS):
                message = {"left": 0x0203, "right": 0x0206, "middle": 0x0209, "x1": 0x020D, "x2": 0x020D}[button]
                self.last_click.pop(button, None)
            else:
                self.last_click[button] = (now, target, point)
        self._post(target, message, mask, pack_point(*local), cleanup)
        self.last_target = target
        self.last_point = point

    def move_to(self, x: int, y: int) -> None:
        with self.lock:
            point = self.map_point(x, y)
            width, height = self.client_size()
            if not self.mouse_buttons and not (0 <= point[0] < width and 0 <= point[1] < height):
                return  # Old recordings often contain incidental motion between windows.
            target = next(iter(self.mouse_buttons.values())) if self.mouse_buttons else self._target_at(point)
            local = win32gui.ScreenToClient(target, win32gui.ClientToScreen(self.hwnd, point))
            self._post(target, win32con.WM_MOUSEMOVE, self._mask(), pack_point(*local))
            self.last_point, self.last_target = point, target

    def mouse_down(self, x: int, y: int, button: str = "left") -> None:
        with self.lock:
            self._button_message(button, True, self.map_point(x, y))

    def mouse_up(self, x: int, y: int, button: str = "left") -> None:
        with self.lock:
            self._button_message(button, False, self.map_point(x, y))

    def click(self, x: int, y: int, button: str = "left") -> None:
        self.mouse_down(x, y, button)
        self.mouse_up(x, y, button)

    def click_client(self, x: int, y: int) -> None:
        with self.lock:
            self._button_message("left", True, (x, y))
            self._button_message("left", False, (x, y))

    def scroll(self, dy: int, dx: int = 0, x: Optional[int] = None, y: Optional[int] = None) -> None:
        with self.lock:
            point = self.map_point(x, y) if x is not None and y is not None else self.last_point
            target = self._target_at(point)
            screen = win32gui.ClientToScreen(self.hwnd, point)
            for amount, message in ((dy, win32con.WM_MOUSEWHEEL), (dx, 0x020E)):
                if amount:
                    self._post(target, message, ((int(amount) * 120 & 0xFFFF) << 16) | self._mask(), pack_point(*screen))

    def _key_target(self) -> int:
        if self.keyboard_target != self.hwnd and self._belongs(self.keyboard_target):
            return self.keyboard_target

        class GuiThreadInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("active", wintypes.HWND), ("focus", wintypes.HWND),
                        ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                        ("move", wintypes.HWND), ("caret", wintypes.HWND), ("rect", wintypes.RECT)]

        info = GuiThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        query = ctypes.WinDLL("user32", use_last_error=True).GetGUIThreadInfo
        query.argtypes = [wintypes.DWORD, ctypes.POINTER(GuiThreadInfo)]
        query.restype = wintypes.BOOL
        thread_id, _ = win32process.GetWindowThreadProcessId(self.hwnd)
        if query(thread_id, ctypes.byref(info)) and self._belongs(int(info.focus or 0)):
            return int(info.focus)
        return self.hwnd

    @staticmethod
    def virtual_key(key: str) -> int:
        name = canonical_key_name(key)
        if name in KEYPAD_KEYS:
            return KEYPAD_KEYS[name].vk
        if name in VK_KEYS:
            return VK_KEYS[name]
        if len(name) == 1:
            if 1 <= ord(name) <= 26:
                name = chr(ord("a") + ord(name) - 1)
            code = win32api.VkKeyScan(name)
            if code != -1:
                return code & 0xFF
        raise BackgroundError(f"后台模式不支持此按键：{key}；可尝试改成“输入文本”步骤。")

    @staticmethod
    def key_lparam(vk: int, up: bool = False, repeated: bool = False, alt: bool = False, key: str = "") -> int:
        keypad = KEYPAD_KEYS.get(canonical_key_name(key))
        scan = keypad.scan if keypad else win32api.MapVirtualKey(vk, 0)
        extended = keypad.extended if keypad else vk in EXTENDED
        value = 1 | (scan << 16)
        if extended:
            value |= 1 << 24
        if alt:
            value |= 1 << 29
        if repeated or up:
            value |= 1 << 30
        if up:
            value |= 1 << 31
        return value

    def key_down(self, key: str) -> None:
        with self.lock:
            vk = self.virtual_key(key)
            target = self.pressed_keys[key][0] if key in self.pressed_keys else self._key_target()
            alt = vk in (18, 164, 165) or bool(set(self.pressed_keys) & {"alt", "alt_l", "alt_r"})
            self._post(target, win32con.WM_SYSKEYDOWN if alt else win32con.WM_KEYDOWN, vk,
                       self.key_lparam(vk, repeated=key in self.pressed_keys, alt=alt, key=key))
            self.pressed_keys[key] = (target, vk, alt)

    def key_up(self, key: str) -> None:
        with self.lock:
            pressed = self.pressed_keys.pop(key, None)
            if pressed:
                target, vk, alt = pressed
                self._post(target, win32con.WM_SYSKEYUP if alt else win32con.WM_KEYUP, vk, self.key_lparam(vk, up=True, alt=alt, key=key))

    def type_text(self, text: str) -> None:
        # WM_CHAR carries UTF-16 directly; the user's clipboard and keyboard stay free.
        data = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r").encode("utf-16-le", errors="replace")
        target = self._key_target()
        for offset in range(0, len(data), 2):
            if self.stop_event.is_set():
                return
            with self.lock:
                self._post(target, win32con.WM_CHAR, int.from_bytes(data[offset:offset + 2], "little"), 1)
            if self.stop_event.wait(0.003):
                return

    def release_all(self) -> None:
        with self.lock:
            for key, (target, vk, alt) in list(self.pressed_keys.items()):
                try:
                    self._post(target, win32con.WM_SYSKEYUP if alt else win32con.WM_KEYUP, vk,
                               self.key_lparam(vk, up=True, alt=alt, key=key), cleanup=True)
                except Exception:
                    logging.debug("后台按键释放失败", exc_info=True)
            self.pressed_keys.clear()
            for button in list(self.mouse_buttons):
                try:
                    self._button_message(button, False, self.last_point, cleanup=True)
                except Exception:
                    logging.debug("后台鼠标释放失败", exc_info=True)
            self.mouse_buttons.clear()
            self.last_click.clear()

    def screenshot(self) -> Any:
        """Request a bounded WM_PRINT of the target's client, never capturing the visible desktop."""
        import numpy as np
        import win32ui

        self.validate()
        width, height = self.client_size()
        if width * height > 32_000_000:
            raise BackgroundError("目标窗口尺寸过大，无法后台识图。")
        handle_dc = win32gui.GetDC(self.hwnd)
        source = win32ui.CreateDCFromHandle(handle_dc)
        memory = source.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source, width, height)
        previous = memory.SelectObject(bitmap)
        try:
            try:
                result = win32gui.SendMessageTimeout(
                    self.hwnd, 0x0317, memory.GetSafeHdc(), 4 | 8 | 16,
                    win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK, 700,
                )
                if result in (None, 0):
                    raise BackgroundError("目标程序不支持后台截图，识图步骤无法运行。")
            except Exception as exc:
                if isinstance(exc, BackgroundError):
                    raise
                raise BackgroundError("目标程序无法提供后台截图，识图步骤无法运行。") from exc
            data = bitmap.GetBitmapBits(True)
            frame = np.flipud(np.frombuffer(data, dtype=np.uint8).reshape((height, width, 4))[:, :, :3]).copy()
            if int(frame.max()) - int(frame.min()) <= 1:
                raise BackgroundError("目标返回空白画面，无法后台识图；可改用坐标步骤。")
            return frame
        finally:
            memory.SelectObject(previous)
            win32gui.DeleteObject(bitmap.GetHandle())
            memory.DeleteDC()
            source.DeleteDC()
            win32gui.ReleaseDC(self.hwnd, handle_dc)
