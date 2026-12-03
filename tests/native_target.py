"""Disposable Win32 windows for integration tests; never targets the user's apps."""
import json
import queue
import sys
import threading
import time

import win32api
import win32con
import win32gui


def main():
    events = []
    commands = queue.Queue()

    def proc(hwnd, message, wp, lp):
        if message == 0x0317:
            events.append([hwnd, message, wp, lp])
            brush = win32gui.CreateSolidBrush(win32api.RGB(220, 96, 32))
            win32gui.FillRect(wp, (220, 20, 310, 90), brush)
            win32gui.DeleteObject(brush)
            win32gui.DrawText(wp, "TAFFI 33", -1, (225, 25, 308, 85), 0)
            return 0
        if message in (0x200, 0x201, 0x202, 0x203, 0x204, 0x205, 0x206, 0x207, 0x208,
                       0x20A, 0x20B, 0x20C, 0x20E, 0x100, 0x101, 0x102, 0x104, 0x105):
            events.append([hwnd, message, wp, lp])
            return 0
        return win32gui.DefWindowProc(hwnd, message, wp, lp)

    wc = win32gui.WNDCLASS()
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.lpszClassName = "TaffiBackgroundTestTarget"
    wc.style = win32con.CS_DBLCLKS
    wc.lpfnWndProc = proc
    wc.hbrBackground = win32con.COLOR_WINDOW + 1
    win32gui.RegisterClass(wc)
    root = win32gui.CreateWindow(wc.lpszClassName, "Taffi disposable background test",
                                win32con.WS_OVERLAPPEDWINDOW, 80, 100, 440, 300, 0, 0, wc.hInstance, None)
    child = win32gui.CreateWindow(wc.lpszClassName, "test surface", win32con.WS_CHILD | win32con.WS_VISIBLE,
                                 20, 20, 160, 70, root, 11, wc.hInstance, None)
    edit = win32gui.CreateWindow("Edit", "", win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER,
                                20, 120, 320, 40, root, 12, wc.hInstance, None)
    win32gui.ShowWindow(root, win32con.SW_SHOWNOACTIVATE)
    cover = win32gui.CreateWindow(wc.lpszClassName, "cover", win32con.WS_OVERLAPPEDWINDOW,
                                 80, 100, 440, 300, 0, 0, wc.hInstance, None)
    win32gui.ShowWindow(cover, win32con.SW_SHOWNOACTIVATE)
    print(json.dumps({"root": root, "child": child, "edit": edit, "cover": cover}), flush=True)

    def reader():
        for line in sys.stdin:
            commands.put(json.loads(line))
        commands.put({"command": "quit"})

    threading.Thread(target=reader, daemon=True).start()
    running = True
    while running:
        win32gui.PumpWaitingMessages()
        try:
            command = commands.get_nowait()
        except queue.Empty:
            time.sleep(0.003)
            continue
        action = command["command"]
        if action == "events":
            result = list(events)
        elif action == "move":
            win32gui.SetWindowPos(root, 0, command["x"], command["y"], 440, 300,
                                 win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER)
            result = True
        elif action == "resize":
            win32gui.SetWindowPos(root, 0, 0, 0, command["width"], command["height"],
                                 win32con.SWP_NOACTIVATE | win32con.SWP_NOMOVE | win32con.SWP_NOZORDER)
            result = True
        elif action == "minimize":
            win32gui.ShowWindow(root, win32con.SW_SHOWMINNOACTIVE)
            result = True
        elif action == "title":
            win32gui.SetWindowText(root, command["title"])
            result = True
        elif action == "text":
            result = win32gui.GetWindowText(edit)
        elif action == "close":
            win32gui.DestroyWindow(root)
            result = True
        elif action == "quit":
            running = False
            result = True
        else:
            result = None
        print(json.dumps(result, ensure_ascii=True), flush=True)
    for hwnd in (root, cover):
        if win32gui.IsWindow(hwnd):
            win32gui.DestroyWindow(hwnd)


if __name__ == "__main__":
    main()
