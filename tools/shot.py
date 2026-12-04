"""给运行中的主窗口截一张图，用于肉眼验收（不改动程序本身）。

用法：
    python tools/shot.py            # 截主窗口到 _shot.png
启动前请先让 python src/app.py 跑起来。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

from PIL import ImageGrab

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

TITLE = "狼蛛设备电量"


def find_window(title: str) -> int | None:
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        n = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == title:
                found.append(hwnd)
        return True

    ctypes.windll.user32.EnumWindows(cb, 0)
    return found[0] if found else None


def main() -> int:
    hwnd = find_window(TITLE)
    if hwnd is None:
        print(f"找不到窗口：{TITLE}")
        return 1
    rect = wt.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
    ctypes.windll.user32.SetForegroundWindow(hwnd)
    time.sleep(0.35)
    box = (rect.left, rect.top, rect.right, rect.bottom)
    out = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "_shot.png")
    ImageGrab.grab(bbox=box, all_screens=True).save(out)
    print(f"已保存 {out}  区域 {box}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
