# -*- coding: utf-8 -*-
"""诊断：休眠前后，HID 句柄到底还活不活？

同时观察三件事：
  1. 被动读：设备空闲时是否还会自己推帧（决定"活动检测"能不能用）
  2. 写探针：每 12 秒写一帧读电量，看写是不是会失败、失败时抛什么异常
  3. 读异常：超时返回空 vs 抛异常，两者含义完全不同（后者=句柄死了）

    python tools/diag_health.py --seconds 90
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import hid  # noqa: E402

from battery import KB_FRAME_LEN, KB_QUERY_BATTERY, build_kb, parse_kb  # noqa: E402

AULA_VID = 0x3554
KB_PID = 0xFA09
USAGE_PAGE = 0xFF02
PROBE_EVERY = 12.0


def open_kb():
    for d in hid.enumerate():
        if d["vendor_id"] == AULA_VID and d["product_id"] == KB_PID \
                and d.get("usage_page") == USAGE_PAGE:
            dev = hid.device()
            dev.open_path(d["path"])
            return dev
    return None


def ts() -> str:
    return time.strftime("%H:%M:%S")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=90)
    args = ap.parse_args()

    dev = open_kb()
    if not dev:
        print("未找到键盘接收器 FA09")
        return 1

    print(f"观察 {args.seconds:.0f}s：被动读 + 每 {PROBE_EVERY:.0f}s 一次写探针")
    print("请在观察期内保持键盘不动，让它自己睡下去\n")

    start = time.monotonic()
    end = start + args.seconds
    next_probe = start + PROBE_EVERY
    frames = 0
    read_timeouts = 0
    read_errors = 0
    last_frame = start

    try:
        while time.monotonic() < end:
            # --- 被动读 ---
            try:
                r = dev.read(64, 200)
            except Exception as e:
                read_errors += 1
                print(f"{ts()}  READ-EXC  {type(e).__name__}: {e}  (累计 {read_errors})")
                r = None
            else:
                if r:
                    p = parse_kb(bytes(r))
                    cmd = f"0x{p['cmd']:02X}" if p else "??"
                    gap = time.monotonic() - last_frame
                    last_frame = time.monotonic()
                    frames += 1
                    print(f"{ts()}  frame    cmd={cmd} len={len(r)}  (距上一帧 {gap:5.1f}s)")
                else:
                    read_timeouts += 1

            # --- 写探针 ---
            now = time.monotonic()
            if now >= next_probe:
                next_probe = now + PROBE_EVERY
                silent = now - last_frame
                rid = 0x00
                try:
                    desc = bytes(dev.get_report_descriptor())
                    from hid_desc import parse_report_descriptor
                    for rs in parse_report_descriptor(desc):
                        rid = rs.report_id
                        break
                except Exception as e:
                    print(f"{ts()}  DESC-EXC  {e}")
                pkt = build_kb(KB_QUERY_BATTERY, rid, KB_FRAME_LEN)
                try:
                    n = dev.write(pkt)
                    write_info = f"write ok ({n}B)"
                except Exception as e:
                    write_info = f"WRITE-EXC {type(e).__name__}: {e}"
                got = None
                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline:
                    try:
                        rr = dev.read(64, 80)
                    except Exception as e:
                        print(f"{ts()}  READ-EXC(after write)  {type(e).__name__}: {e}")
                        break
                    if rr:
                        pp = parse_kb(bytes(rr))
                        if pp and pp["cmd"] == KB_QUERY_BATTERY and pp["len"] >= 1:
                            got = pp["data"][0]
                            break
                print(f"{ts()}  PROBE    {write_info} -> "
                      f"{'battery=' + str(got) if got is not None else 'NO-REPLY'} "
                      f"(已静默 {silent:5.1f}s)")
    except KeyboardInterrupt:
        pass
    finally:
        try:
            dev.close()
        except Exception:
            pass

    print("\n汇总：帧 %d，读超时 %d，读异常 %d" % (frames, read_timeouts, read_errors))
    return 0


if __name__ == "__main__":
    sys.exit(main())
