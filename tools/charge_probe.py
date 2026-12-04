"""抓键盘的原始状态帧，用来找"正在充电"的标志位。

用法：
    python tools/charge_probe.py --seconds 40

会每隔 1.5 秒发一次 0x4A（电量）和 0x05（状态块），把收到的每一帧
连 RID 一起完整打出来。对比"插线 / 拔线"两轮的结果，就能看出
哪个字节在变，以及变化是稳定的还是偶发的。

注意：这个工具会持续写入，会重置键盘的 30 秒空闲计时器（灯不会灭）。
只在诊断时用，别在正常使用中挂着。
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from battery import (  # noqa: E402
    KB_FRAME_LEN,
    KB_QUERY_BATTERY,
    KB_QUERY_STATUS,
    build_kb,
    find_aula_devices,
    parse_kb,
)

KB_PID = 0xFA09


def dump(tag: str, raw: bytes) -> None:
    body = raw[1:]
    p = parse_kb(raw)
    if p is None:
        print(f"  {tag}  raw={raw.hex(' ')}")
        return
    data = bytes(p["data"])
    print(f"  {tag}  cmd=0x{p['cmd']:02X} st=0x{p['status']:02X} "
          f"idx=0x{p['index']:02X} len={p['len']:<2} "
          f"data={data.hex(' '):<23} | {raw.hex(' ')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--label", default="", help="本轮标签，比如 插线 / 拔线")
    args = ap.parse_args()

    dev = None
    for d in find_aula_devices():
        if d.pid == KB_PID:
            dev = d
            break
    if dev is None:
        print("没有找到键盘接收器 0xFA09")
        return 1
    dev.open()
    print(f"== {args.label or '采集'} ==  键盘 0x{dev.pid:04X} "
          f"帧长={dev.out_len} report_id=0x{dev.report_id:02X}")
    print(f"   时长 {args.seconds:.0f}s，每 {args.interval:.1f}s 一轮\n")

    end = time.monotonic() + args.seconds
    round_no = 0
    while time.monotonic() < end:
        round_no += 1
        t = time.strftime("%H:%M:%S")
        print(f"[{t}] 第 {round_no} 轮")
        for label, cmd in (("BAT", KB_QUERY_BATTERY), ("STA", KB_QUERY_STATUS)):
            frames = dev._collect(build_kb(cmd, dev.report_id, KB_FRAME_LEN),
                                  window_ms=420)
            if not frames:
                print(f"  {label}  (无应答)")
            for f in frames:
                if f[1] == cmd:
                    dump(label, f)
        print()
        time.sleep(args.interval)

    dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
