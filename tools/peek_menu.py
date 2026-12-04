"""把托盘右键菜单单独弹出来看一眼（验证菜单项与勾选态），不启动主程序。

用法：
    python tools/peek_menu.py [on|off]      # 默认 on，即带勾
产物：
    _menu_shot.png
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import tray as t  # noqa: E402

user32 = t.user32
CLASS = "PeekMenuWnd"


def main() -> int:
    want = (sys.argv[1] if len(sys.argv) > 1 else "on").lower() != "off"

    wc = t.WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(t.WNDCLASSEXW)
    wc.lpfnWndProc = ctypes.cast(
        t.WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l)),
        ctypes.c_void_p)
    wc.hInstance = t.kernel32.GetModuleHandleW(None)
    wc.lpszClassName = CLASS
    user32.RegisterClassExW(ctypes.byref(wc))
    hwnd = user32.CreateWindowExW(0, CLASS, "peek", 0x80000000, 0, 0, 1, 1,
                                  None, None, wc.hInstance, None)
    if not hwnd:
        print("建窗失败", ctypes.get_last_error())
        return 1
    user32.ShowWindow(hwnd, 5)          # 不可见的窗口抢不到前台，菜单弹不出来

    ti = t.TrayIcon(None)
    ti.hwnd = hwnd
    ti.meter_on = want
    ti.autostart_on = want

    user32.SetCursorPos(1200, 900)

    def shoot() -> None:
        # TrackPopupMenu 是模态的，只能在主线程跑；截图交给后台线程。
        import time as _t
        from PIL import ImageGrab
        _t.sleep(1.5)
        ImageGrab.grab(all_screens=True).save("_menu_full.png")
        ImageGrab.grab(bbox=(1100, 830, 1700, 1080),
                       all_screens=True).save("_menu_shot.png")
        print("已写入 _menu_shot.png", flush=True)
        _t.sleep(0.6)
        user32.keybd_event(0x1B, 0, 0, 0)
        user32.keybd_event(0x1B, 0, 2, 0)
        print("已发 Esc", flush=True)

    threading.Thread(target=shoot, daemon=True).start()
    ti._show_menu()                      # 主线程里跑，否则菜单不认模态
    time.sleep(0.3)
    user32.DestroyWindow(hwnd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
