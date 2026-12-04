"""诊断键盘休眠被阻止的原因。

对比两种行为，判断是谁在阻止键盘进入 30 秒休眠：
  模式 read  —— 只打开句柄并读取，从不写入
  模式 write —— 每 N 秒发一次电量查询（当前程序的做法）

判据：键盘醒着时会周期推送心跳帧（cmd=0x4A，data 固定）。
      若长时间收不到任何帧，说明它真的睡下去了。
用法：
  python tools/idle_probe.py --mode read  --seconds 120
  python tools/idle_probe.py --mode write --seconds 120 --interval 15
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import hid
from battery import AULA_VID, KB_FRAME_LEN, build_kb, parse_kb  # noqa: E402

KB_PID = 0xFA09
USAGE_PAGE = 0xFF02


def hexs(b):
    return " ".join(f"{x:02X}" for x in bytes(b))


def find_path():
    for d in hid.enumerate():
        if d["vendor_id"] == AULA_VID and d["product_id"] == KB_PID \
                and d.get("usage_page") == USAGE_PAGE:
            return d["path"]
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["read", "write"], default="read")
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--interval", type=float, default=15.0)
    args = ap.parse_args()

    path = find_path()
    if not path:
        print("未找到键盘接口")
        return 1

    dev = hid.device()
    dev.open_path(path)
    rid = 0x13
    try:
        from battery import AulaDevice
        for d in hid.enumerate():
            if d["vendor_id"] == AULA_VID and d["product_id"] == KB_PID \
                    and d.get("usage_page") == USAGE_PAGE:
                rid = AulaDevice(d).report_id
                break
    except Exception:
        pass

    print(f"模式={args.mode}  时长={args.seconds:.0f}s  report_id=0x{rid:02X}")
    if args.mode == "read":
        print("只读，绝不写入 —— 观察心跳是否停止\n")
    else:
        print(f"每 {args.interval:.0f}s 写一次查询 —— 复现程序的行为\n")

    t0 = time.monotonic()
    last_frame = t0
    max_gap = 0.0
    gap_at = 0.0
    frames = 0
    next_write = t0

    while True:
        now = time.monotonic()
        elapsed = now - t0
        if elapsed >= args.seconds:
            break

        if args.mode == "write" and now >= next_write:
            dev.write(build_kb(0x4A, rid, KB_FRAME_LEN))
            print(f"  {elapsed:5.1f}s >> 发送查询")
            next_write = now + args.interval

        r = dev.read(64, 120)
        now = time.monotonic()
        if r:
            gap = now - last_frame
            if gap > max_gap:
                max_gap = gap
                gap_at = now - t0
            frames += 1
            p = parse_kb(bytes(r))
            cmd = p["cmd"] if p else -1
            data = " ".join(f"{x:02X}" for x in p["data"][:4]) if p else hexs(r)[:20]
            print(f"  {now - t0:5.1f}s << cmd=0x{cmd:02X} {data}   (间隔 {gap:4.1f}s)")
            last_frame = now

    tail = time.monotonic() - last_frame
    print(f"\n合计 {frames} 帧，最大静默 {max_gap:.1f}s（出现在 {gap_at:.0f}s 处），"
          f"结束时已静默 {tail:.1f}s")
    if max_gap >= 25:
        print("结论：出现 >=25s 静默 —— 只打开句柄/读取【不会】阻止休眠")
    else:
        print("结论：全程心跳不断（最大静默 %.1fs）—— 打开句柄本身就在维持唤醒" % max_gap)
    dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
