"""鼠标链路/充电状态长时间记录器（v2：按命令字校验，附带被动抓帧）。

用法：
    python tools/mouse_state_log.py --seconds 600 --out logs/mouse_probe2.log

每秒：
    0x03 online   —— 接收器认为"鼠标在不在线"（在线=1，掉线/睡死=0）
    0x04 battery  —— data = [电量, 标志, 电压高, 电压低]，有应答说明射频通
    0x0F charging —— 本机固件回 status=0x01 空包（不支持），仅作对照
顺带把等待期间设备主动推上来的帧（PUSH）也记下来。

每行都带毫秒级墙钟时间，事后可按"什么时候放上/拿下充电仓"对齐时间线。
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from battery import build_compx, find_aula_devices  # noqa: E402

MOUSE_PID = 0xFB35
FRAME_LEN = 16


def ask(dev, cmd: int, window_ms: int = 300):
    """发一条，只认命令字对得上的应答（回显与积压帧都不算）。"""
    seen = []
    for f in dev._collect(build_compx(cmd, dev.report_id, FRAME_LEN),
                          window_ms=window_ms):
        f = bytes(f)
        if len(f) < 7 or f[0] != dev.report_id:
            continue
        if all(b == 0 for b in f[2:-1]):
            continue          # 回显
        if f[1] != cmd:
            seen.append(("其它", f))
            continue
        return f, seen
    return None, seen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--out", default="logs/mouse_probe2.log")
    args = ap.parse_args()

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    fh = open(args.out, "a", encoding="utf-8")

    def w(line: str) -> None:
        fh.write(line + "\n")
        fh.flush()
        print(line, flush=True)

    dev = None
    for d in find_aula_devices():
        if d.pid == MOUSE_PID:
            dev = d
            break
    if dev is None:
        w("没有找到鼠标接收器 0xFB35")
        return 1
    dev.open()
    w(f"=== 开始 {time.strftime('%H:%M:%S')} pid=0x{dev.pid:04X} "
      f"rid=0x{dev.report_id:02X} ===")

    end = time.monotonic() + args.seconds
    while time.monotonic() < end:
        t = time.strftime("%H:%M:%S")
        ms = int((time.time() % 1) * 1000)
        onl, extra = ask(dev, 0x03)
        bat, extra2 = ask(dev, 0x04)
        extra += extra2

        if bat is None:
            bat_txt = "bat=----            "
        else:
            body = bat[1:]
            pct = body[5] if body[4] >= 1 else None
            d1 = body[6] if body[4] >= 2 else None
            volt = (body[7] << 8 | body[8]) if len(body) >= 9 else 0
            bat_txt = (f"bat={pct:3d}% d1=0x{d1:02X} v={volt}mV")

        onl_txt = "onl=--" if onl is None else (
            f"onl=0x{onl[6]:02X} st=0x{onl[2]:02X} len={onl[5]}")
        line = f"{t}.{ms:03d} {onl_txt}  {bat_txt}  raw={'-' if bat is None else bat.hex(' ')}"
        if extra:
            line += "  other=" + ",".join(f.hex(" ") for _, f in extra)
        w(line)
        time.sleep(args.interval)

    w(f"=== 结束 {time.strftime('%H:%M:%S')} ===")
    dev.close()
    fh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
