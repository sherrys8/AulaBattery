# -*- coding: utf-8 -*-
"""无界面跑一遍 Poller，验证"设备睡着时一个字都不发"。

    python tools/test_poller.py --seconds 60
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import app  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=60)
    args = ap.parse_args()

    log_path = app.LOG_PATH
    before = 0
    if os.path.exists(log_path):
        before = os.path.getsize(log_path)

    q: queue.Queue = queue.Queue()
    mon = app.rawinput_mon.RawInputMonitor()
    mon.start()
    mon.ready.wait(2)
    print("rawinput:", mon.failed or "ok")
    p = app.Poller(q, mon)
    p.start()

    t0 = time.monotonic()
    last_print = 0.0
    try:
        while time.monotonic() - t0 < args.seconds:
            try:
                snap = q.get(timeout=0.5)
            except queue.Empty:
                continue
            now = time.monotonic()
            if now - last_print < 5:
                continue
            last_print = now
            parts = []
            for pid, info in snap.items():
                ok = info.get("ok_at")
                age = "-" if not ok else f"{time.time() - ok:.0f}s"
                parts.append(f"{info['name']}={info['battery']} (上次 {age} 前)")
            print(f"{time.strftime('%H:%M:%S')}  " + " | ".join(parts) or "空")
    except KeyboardInterrupt:
        pass
    finally:
        p.stop()
        time.sleep(0.4)

    print("\n--- 本轮新增日志 ---")
    if os.path.exists(log_path):
        with open(log_path, encoding="utf-8") as fp:
            fp.seek(before)
            sys.stdout.write(fp.read())
    return 0


if __name__ == "__main__":
    sys.exit(main())
