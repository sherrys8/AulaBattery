"""诊断：任务栏电量条的渲染与位置。

用法：
    python tools/diag_meter.py [秒数]
"""

from __future__ import annotations

import ctypes
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.taskbar_meter import (STATE_CHARGE, STATE_FULL, STATE_OFF, STATE_OK,
                               RECT, TaskbarMeter, user32)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    meter = TaskbarMeter()
    meter.start()
    meter._ready.wait(3.0)
    print("failed =", meter.failed)
    meter.set("kb", 87, STATE_OK)
    meter.set("ms", 64, STATE_CHARGE)
    time.sleep(0.8)

    hwnd = meter._hwnd
    r = RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    print(f"hwnd={hwnd} rect=({r.left},{r.top}) {r.right - r.left}x{r.bottom - r.top}")

    from PIL import ImageGrab
    box = (r.left - 24, r.top - 12, r.right + 24, r.bottom + 12)
    img = ImageGrab.grab(bbox=box, all_screens=True)
    out = os.path.join(ROOT, "_meter_screen.png")
    img.resize((img.width * 3, img.height * 3)).save(out)
    print("已保存", out, "区域", box)

    meter.set("ms", 100, STATE_FULL)
    time.sleep(1.2)
    img = ImageGrab.grab(bbox=box, all_screens=True)
    out2 = os.path.join(ROOT, "_meter_full.png")
    img.resize((img.width * 3, img.height * 3)).save(out2)
    print("已保存", out2)

    meter.stop()
    time.sleep(0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
