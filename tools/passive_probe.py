# -*- coding: utf-8 -*-
"""对照实验：完全不打扰键盘，只看它自己推什么。

与 sleep_probe.py 的区别：这里一次都不写 HID，纯粹被动读。
用来判断「键盘本来就在持续推送」还是「被我们的查询唤醒才推送」。

    python tools/passive_probe.py --minutes 3
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import hid  # noqa: E402

from battery import KB_FRAME_LEN, parse_kb  # noqa: E402

AULA_VID = 0x3554
KB_PID = 0xFA09
USAGE_PAGE = 0xFF02


def open_kb():
    for d in hid.enumerate():
        if d["vendor_id"] == AULA_VID and d["product_id"] == KB_PID \
                and d.get("usage_page") == USAGE_PAGE:
            dev = hid.device()
            dev.open_path(d["path"])
            return dev
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=3)
    args = ap.parse_args()

    dev = open_kb()
    if not dev:
        print("未找到键盘接收器 FA09")
        return 1

    print(f"被动监听 {args.minutes} 分钟，全程不发送任何报文\n")
    print(f"{'窗口':>10} {'帧数':>5}  命令分布")
    print("-" * 46)

    start = time.monotonic()
    end = start + args.minutes * 60
    win_start = start
    counts: dict = {}
    total = 0
    peak_gap = 0.0
    last_t = start

    try:
        while time.monotonic() < end:
            r = dev.read(64, 400)
            now = time.monotonic()
            if r:
                p = parse_kb(bytes(r))
                key = f"0x{p['cmd']:02X}" if p else "??"
                counts[key] = counts.get(key, 0) + 1
                total += 1
                peak_gap = max(peak_gap, now - last_t)
                last_t = now

            if now - win_start >= 10:
                dist = " ".join(f"{k}×{v}" for k, v in sorted(counts.items())) or "—"
                print(f"{time.strftime('%H:%M:%S', time.localtime()):>10} "
                      f"{sum(counts.values()):>5}  {dist}")
                counts = {}
                win_start = now
    except KeyboardInterrupt:
        pass
    finally:
        dev.close()

    elapsed = time.monotonic() - start
    print("-" * 46)
    print(f"总计 {total} 帧 / {elapsed:.0f}s，平均每 {elapsed / max(total, 1):.1f}s 一帧")
    print(f"最长静默间隔 {peak_gap:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
