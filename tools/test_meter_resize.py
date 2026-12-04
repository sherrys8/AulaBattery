"""临时验证：胶囊宽度随内容变化时，窗口会不会跟着改尺寸并重新定位。"""

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.taskbar_meter import (RECT, STATE_CHARGE, STATE_OK, TaskbarMeter,
                               user32)


def rect_of(hwnd):
    r = RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def main() -> int:
    m = TaskbarMeter()
    m.start()
    m._ready.wait(3.0)
    if m.failed:
        print("失败", m.failed)
        return 1

    steps = [
        ("正常 87 / 64", ("kb", 87, STATE_OK), ("ms", 64, STATE_OK)),
        ("键盘充电中", ("kb", 87, STATE_CHARGE), ("ms", 64, STATE_OK)),
        ("都充电中", ("kb", 87, STATE_CHARGE), ("ms", 64, STATE_CHARGE)),
        ("都低电", ("kb", 9, STATE_OK), ("ms", 15, STATE_OK)),
    ]
    for label, a, b in steps:
        m.set(*a)
        m.set(*b)
        time.sleep(1.2)
        print(f"{label:<14} rect={rect_of(m._hwnd)}")

    m.stop()
    time.sleep(0.4)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
