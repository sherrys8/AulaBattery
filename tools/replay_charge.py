"""把抓包日志按**真实取值规则**回放，验证"充电中 / 已充满 / 未充电"。

用法：
    python tools/replay_charge.py logs/mouse_probe3.log

日志行形如：
    23:55:42.684 onl=0x01 ... bat=100% d1=0x01 v=4164mV  raw=08 04 ...  other=08 04 ...,08 0a ...
其中 `raw` 是本次认定的应答，`other` 是同一窗口里顺带收到的其它帧。

关键：鼠标在充电仓上时，一次查询会收到**两帧自相矛盾**的 0x04
（`100% / 未充电` 和 `95% / 充电中`）。`app.quick_read()` 的处理是
"电量取最大、充电标志按位或"，这里照做 —— 只取第一帧会让界面随机跳。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from app import MOUSE_FULL_HOLD, MOUSE_PID, next_charge_state  # noqa: E402


def frames_of(line: str) -> list[bytes]:
    """把一行里的 raw / other 全部拆成字节串，只留 0x04 应答。"""
    out = []
    for key in ("raw=", "other="):
        if key not in line:
            continue
        chunk = line.split(key, 1)[1]
        for part in chunk.strip().split(","):
            hexs = part.strip().split("  ")[0]
            if not hexs or hexs == "-":
                continue
            try:
                b = bytes.fromhex(hexs)
            except ValueError:
                continue
            if len(b) >= 8 and b[1] == 0x04:
                out.append(b)
    return out


def parse(path: str) -> list[tuple[str, int, int]]:
    """返回 [(时间字符串, 合并电量, 合并标志)]，只保留含 0x04 的行。"""
    rows = []
    for ln in open(path, encoding="utf-8"):
        hits = frames_of(ln)
        if not hits:
            continue
        level = max(h[6] for h in hits)
        flag = 0
        for h in hits:
            flag |= h[7]
        rows.append((ln.split()[0][:8], level, flag))
    return rows


def hms(s: str) -> float:
    hh, mm, ss = s.split(":")
    return int(hh) * 3600 + int(mm) * 60 + float(ss)


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "logs/mouse_probe3.log"
    rows = parse(path)
    if not rows:
        print("没解析到样本")
        return 1

    print(f"回放 {path}：{len(rows)} 个样本，{rows[0][0]} ~ {rows[-1][0]}\n")

    state = None
    seen = -1e9
    first = hms(rows[0][0])
    label = ""
    shown = None
    changes = 0
    for t, level, flag in rows:
        now = hms(t) - first
        # 与 Poller 一致：充电期间（含刚充满的 90 秒）电量只涨不回落
        warm = bool(state) or (now - seen < 90.0)
        if warm and shown is not None and 0 <= shown - level <= 5:
            level = shown
        shown = level
        new, seen = next_charge_state(MOUSE_PID, flag, state, seen, now,
                                      battery=level)
        full = (new is False and level >= 100
                and now - seen < MOUSE_FULL_HOLD)
        cur = "充电中" if new else ("已充满" if full else "未充电")
        if cur != label:
            changes += 1
            print(f"  {t}  {cur:<4}  （d1=0x{flag:02X} bat={level:3d}%）")
            label = cur
        state = new
    print(f"\n共 {len(rows)} 个样本，状态变化 {changes} 次"
          f"（物理上只放上/拿下各一次，变化越少越稳定）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
