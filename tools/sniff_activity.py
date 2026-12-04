# -*- coding: utf-8 -*-
"""验证：能不能从"标准集合"（键盘/鼠标接口）只读地看到用户操作？

这是判断"设备醒着"的最佳信号源：
    · 标准集合只读就行，不需要写任何报文 → 不会重置空闲计时器，不影响熄灯
    · 按键/移动一定会在标准集合上出现（否则系统就没法打字、移动光标）

    python tools/sniff_activity.py --seconds 40
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import hid  # noqa: E402

AULA_VID = 0x3554
TARGETS = {
    0xFA09: ("键盘", 0x0001, 0x0006),   # Generic Desktop / Keyboard
    0xFB35: ("鼠标", 0x0001, 0x0002),   # Generic Desktop / Mouse
}


def open_std(pid: int, page: int, usage: int):
    """打开该设备的标准集合。优先 interface 0（系统真正在用的那个）。"""
    cands = [d for d in hid.enumerate(AULA_VID, pid)
             if d.get("usage_page") == page and d.get("usage") == usage]
    cands.sort(key=lambda d: d.get("interface_number", 99))
    for d in cands:
        try:
            dev = hid.device()
            dev.open_path(d["path"])
            return dev, d
        except Exception as e:
            print(f"  open failed itf={d.get('interface_number')}: {e}")
    return None, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=40)
    args = ap.parse_args()

    handles = []
    for pid, (label, page, usage) in TARGETS.items():
        dev, info = open_std(pid, page, usage)
        if dev:
            print(f"{label} 标准集合已打开 pid=0x{pid:04X} itf={info.get('interface_number')}")
            handles.append((label, dev))
        else:
            print(f"{label} 标准集合打开失败 pid=0x{pid:04X}")

    if not handles:
        return 1

    print(f"\n监听 {args.seconds:.0f}s —— 请在这段时间里打几个字、动一下鼠标\n")
    counts = {label: 0 for label, _ in handles}
    end = time.monotonic() + args.seconds
    last_report = {label: 0.0 for label, _ in handles}

    try:
        while time.monotonic() < end:
            for label, dev in handles:
                try:
                    r = dev.read(64, 60)
                except Exception as e:
                    print(f"{time.strftime('%H:%M:%S')} {label} 读异常: {e}")
                    continue
                if not r:
                    continue
                counts[label] += 1
                now = time.monotonic()
                gap = now - last_report[label]
                last_report[label] = now
                body = bytes(r)
                print(f"{time.strftime('%H:%M:%S')} {label} len={len(body):2d} "
                      f"{body[:10].hex(' ')}  (+{gap:.1f}s)")
    except KeyboardInterrupt:
        pass
    finally:
        for _, dev in handles:
            try:
                dev.close()
            except Exception:
                pass

    print("\n合计：", ", ".join(f"{k} {v} 帧" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
