"""抓鼠标 Compx 接收器的原始应答，用来找"正在充电"的标志位。

用法：
    python tools/mouse_charge_probe.py --seconds 40
    python tools/mouse_charge_probe.py --seconds 40 --label 充电中

每轮依次发 0x04(电量) / 0x0F(充电?) / 0x03(在线?) / 0x1A(连接类型)，
把收到**每一帧**的完整十六进制打出来（不做回显过滤，回显也留着对比），
再被动监听 2 秒，看设备会不会自己往上报状态变化。

对比"在充电仓上 / 拿下来"两轮的整帧差异，就能确定标志位在哪个字节。
注意：被动监听不写入；主动查询会唤醒鼠标，诊断时用，别常挂。
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from battery import (  # noqa: E402
    CMD_BATTERY,
    CMD_CHARGING,
    CMD_CONN_TYPE,
    CMD_ONLINE,
    build_compx,
    find_aula_devices,
)

MOUSE_PID = 0xFB35
FRAME_LEN = 16

CMDS = (
    ("BAT", CMD_BATTERY),
    ("CHG", CMD_CHARGING),
    ("ONL", CMD_ONLINE),
    ("CONN", CMD_CONN_TYPE),
)


def dump(tag: str, raw: bytes) -> None:
    body = raw[1:]
    if len(body) < 6:
        print(f"  {tag}  raw={raw.hex(' ')}")
        return
    print(f"  {tag}  cmd=0x{body[0]:02X} st=0x{body[1]:02X} "
          f"len={body[4]:<2} data={body[5:5 + body[4]].hex(' '):<23} "
          f"| {raw.hex(' ')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--label", default="", help="本轮标签，比如 充电中 / 未充电")
    ap.add_argument("--passive", type=float, default=2.0, help="每轮被动监听秒数")
    args = ap.parse_args()

    dev = None
    for d in find_aula_devices():
        if d.pid == MOUSE_PID:
            dev = d
            break
    if dev is None:
        print("没有找到鼠标接收器 0xFB35")
        return 1

    dev.open()
    print(f"== {args.label or '采集'} ==  鼠标 0x{dev.pid:04X} "
          f"帧长={dev.out_len} report_id=0x{dev.report_id:02X}")
    print(f"   时长 {args.seconds:.0f}s，每 {args.interval:.1f}s 一轮，"
          f"每轮被动监听 {args.passive:.1f}s\n")

    end = time.monotonic() + args.seconds
    round_no = 0
    while time.monotonic() < end:
        round_no += 1
        print(f"[{time.strftime('%H:%M:%S')}] 第 {round_no} 轮")
        dev._drain(200)
        for label, cmd in CMDS:
            frames = dev._collect(build_compx(cmd, dev.report_id, FRAME_LEN),
                                  window_ms=420)
            if not frames:
                print(f"  {label}  (无应答 / 仅回显)")
            for f in frames:
                # 回显帧数据段全零，也要打出来，方便确认"到底回没回"
                dump(label + ("*" if all(b == 0 for b in f[2:-1]) else " "), f)

        # 被动监听：不写任何东西，看鼠标会不会自己推
        deadline = time.monotonic() + args.passive
        pushed = 0
        while time.monotonic() < deadline:
            raw = dev.read_raw(timeout_ms=150)
            if raw:
                pushed += 1
                dump("PUSH", raw)
        if not pushed:
            print("  PUSH  (静默)")
        print()
        time.sleep(args.interval)

    dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
