# -*- coding: utf-8 -*-
"""诊断：主动轮询是否阻止键盘进入休眠。

每轮做三件事：
  1. 统计两轮之间键盘主动推送了多少帧（= 间隙里键盘是否醒着）
  2. 发 0x4A 读电量，记录是否应答、耗时
  3. 发 0x05 读状态块，区分"接收器醒着"还是"键盘醒着"

输出 CSV，便于事后看规律。

    python tools/sleep_probe.py --minutes 4 --interval 5
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import hid  # noqa: E402

from battery import (  # noqa: E402
    KB_FRAME_LEN,
    KB_QUERY_BATTERY,
    build_kb,
    parse_kb,
)

AULA_VID = 0x3554
KB_PID = 0xFA09
USAGE_PAGE = 0xFF02


def open_kb():
    from battery import AulaDevice
    for d in hid.enumerate():
        if d["vendor_id"] == AULA_VID and d["product_id"] == KB_PID \
                and d.get("usage_page") == USAGE_PAGE:
            a = AulaDevice(d)
            a.open()
            return a._dev, a.report_id
    return None, None


def drain_count(dev, window_ms: int = 60):
    """把缓冲区里的积压帧全部取出，返回 (帧列表, 耗时)。"""
    frames = []
    t0 = time.monotonic()
    deadline = t0 + window_ms / 1000
    while time.monotonic() < deadline:
        r = dev.read(64, 5)
        if not r:
            break
        frames.append(bytes(r))
    return frames, time.monotonic() - t0


def collect(dev, window_ms: int):
    """收帧，返回 [(report, 距发送的毫秒数)]。"""
    frames = []
    t0 = time.monotonic()
    deadline = t0 + window_ms / 1000
    while time.monotonic() < deadline:
        r = dev.read(64, 40)
        if r:
            frames.append((bytes(r), (time.monotonic() - t0) * 1000))
    return frames


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=4)
    ap.add_argument("--interval", type=float, default=5)
    ap.add_argument("--window", type=int, default=420,
                    help="等待应答的窗口毫秒数")
    args = ap.parse_args()

    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "captures", f"sleep_probe_{time.strftime('%H%M%S')}.csv")
    os.makedirs(os.path.dirname(out), exist_ok=True)

    dev, rid = open_kb()
    if not dev:
        print("未找到键盘接收器 FA09")
        return 1

    rows = []
    deadline = time.monotonic() + args.minutes * 60
    idx = 0
    print(f"report id = 0x{rid:02X}   采集 {args.minutes} 分钟，间隔 {args.interval}s")
    print(f"{'#':>3} {'时间':>8} {'间隙帧':>6} {'0x4A':>5} {'电量':>4} {'耗时':>6} {'0x05':>5} {'备注'}")
    try:
        while time.monotonic() < deadline:
            idx += 1
            ts = time.time()

            # 1) 间隙里的积压帧（上一轮结束后键盘主动推的）
            gap_frames, gap_ms = drain_count(dev, 120)
            gap_cmds = []
            for f in gap_frames:
                p = parse_kb(f)
                gap_cmds.append(f"{p['cmd']:02X}" if p else "??")

            # 2) 读电量
            t0 = time.monotonic()
            dev.write(build_kb(KB_QUERY_BATTERY, rid, KB_FRAME_LEN))
            replies = collect(dev, args.window)
            elapsed = time.monotonic() - t0
            battery = None
            latency = None
            for f, ms in replies:
                p = parse_kb(f)
                if p and p["cmd"] == KB_QUERY_BATTERY and p["len"] >= 1:
                    battery = p["data"][0]
                    latency = ms

            # 3) 状态块 0x05，判断接收器/键盘谁醒着
            dev.write(build_kb(0x05, rid, KB_FRAME_LEN))
            st_frames = collect(dev, 300)
            st_ok = any(parse_kb(f) and parse_kb(f)["cmd"] == 0x05 and parse_kb(f)["len"] >= 1
                        for f, _ in st_frames)

            note = ""
            if battery is None and st_ok:
                note = "接收器醒/键盘睡"
            elif battery is None:
                note = "整体无应答"
            elif gap_frames:
                note = "间隙有推送"

            row = {
                "idx": idx,
                "time": time.strftime("%H:%M:%S"),
                "gap_frames": len(gap_frames),
                "gap_cmds": "|".join(gap_cmds),
                "battery_ok": battery is not None,
                "battery": battery if battery is not None else "",
                "latency_ms": int(latency) if latency is not None else "",
                "elapsed_ms": int(elapsed * 1000),
                "status_ok": st_ok,
                "note": note,
            }
            rows.append(row)
            print(f"{idx:>3} {row['time']:>8} {len(gap_frames):>6} "
                  f"{'OK' if battery is not None else '--':>5} "
                  f"{row['battery']!s:>4} "
                  f"{str(row['latency_ms']) + 'ms' if battery is not None else '-':>7} "
                  f"{row['elapsed_ms']:>5}ms "
                  f"{'OK' if st_ok else '--':>5} {note}")

            time.sleep(max(0.0, args.interval - elapsed))
    except KeyboardInterrupt:
        pass
    finally:
        dev.close()

    with open(out, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    ok = sum(1 for r in rows if r["battery_ok"])
    print(f"\n共 {len(rows)} 轮，成功 {ok}，失败 {len(rows) - ok}")
    print(f"CSV: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
