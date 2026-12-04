"""临时探针：打印 60 秒内所有 RawInput 事件的来源 PID。

用来确认"有线模式下按键来自哪个设备"。
"""

from __future__ import annotations

import os
import sys
import time
import collections

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

import rawinput_mon as r  # noqa: E402

seen = collections.Counter()
first = {}


def on_event(pid, kind):
    seen[(pid, kind)] += 1
    if (pid, kind) not in first:
        first[(pid, kind)] = time.strftime("%H:%M:%S")
        print(f"{first[(pid, kind)]}  首次收到 pid=0x{pid:04X} ({kind})", flush=True)


def main() -> int:
    seconds = 60
    mon = r.RawInputMonitor(on_event=on_event)
    mon.start()
    mon.ready.wait(3)
    if mon.failed:
        print("启动失败:", mon.failed)
        return 1
    print(f"监听 {seconds} 秒，请按键……\n", flush=True)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(1)

    print("\n=== 汇总 ===")
    if not seen:
        print("一条输入事件都没收到")
    for (pid, kind), n in seen.most_common():
        print(f"  pid=0x{pid:04X} {kind:<5} {n:>4} 次   首次 {first[(pid, kind)]}")
    mon.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
