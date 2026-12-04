"""探测任务栏窗口结构，为"任务栏常驻电量条"找锚点。

重点看两件事：
  1. Shell_TrayWnd / TrayNotifyWnd 的位置和大小
  2. 通知区域里那个 ^（溢出）按钮叫什么、在哪 —— 电量条要贴在它左边

用法：
    python tools/probe_taskbar.py
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

u = ctypes.windll.user32
k32 = ctypes.windll.kernel32

u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
u.FindWindowW.restype = ctypes.c_void_p
u.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                            ctypes.c_wchar_p, ctypes.c_wchar_p]
u.FindWindowExW.restype = ctypes.c_void_p
u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.IsWindowVisible.argtypes = [ctypes.c_void_p]
u.GetParent.argtypes = [ctypes.c_void_p]
u.GetParent.restype = ctypes.c_void_p
u.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
u.GetWindowLongW.restype = ctypes.c_long

GWL_STYLE = -16
WS_CHILD = 0x40000000

ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)


def classname(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, buf, 256)
    return buf.value


def title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def rect(hwnd):
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def dump(hwnd, depth=0, max_depth=4):
    if not hwnd:
        return
    l, t, r, b = rect(hwnd)
    style = u.GetWindowLongW(hwnd, GWL_STYLE)
    visible = bool(u.IsWindowVisible(hwnd))
    print(f"{'  ' * depth}{classname(hwnd)!r} [{hwnd}] "
          f"{l},{t} {r - l}x{b - t} "
          f"{'child' if style & WS_CHILD else 'popup'} "
          f"{'vis' if visible else 'hidden'} "
          f"{title(hwnd)!r}")
    if depth >= max_depth:
        return

    kids = []

    @ENUMPROC
    def cb(child, _):
        kids.append(child)
        return True

    u.EnumChildWindows.argtypes = [ctypes.c_void_p, ENUMPROC, ctypes.c_void_p]
    u.EnumChildWindows(hwnd, cb, None)
    for child in kids:
        dump(child, depth + 1, max_depth)


def screen():
    print("== 屏幕 ==")
    print(f"  {u.GetSystemMetrics(0)}x{u.GetSystemMetrics(1)}")
    print()
    print("== 任务栏 ==")
    dump(u.FindWindowW("Shell_TrayWnd", None), 0, 4)
    print()
    print("== 溢出窗口（点 ^ 才出现，这里通常是隐藏的）==")
    dump(u.FindWindowW("NotifyIconOverflowWindow", None), 0, 2)


if __name__ == "__main__":
    screen()
