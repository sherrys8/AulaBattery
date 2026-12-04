"""分析 mouse_probe3.log：d1 翻转点、0x0A 事件帧、电量/标志组合分布。"""
import sys
import collections

path = sys.argv[1] if len(sys.argv) > 1 else "logs/mouse_probe3.log"
rows = []      # (time, pct, d1, volt)
events = []    # (time, frame)
for ln in open(path, encoding="utf-8"):
    ln = ln.strip()
    if not ln.startswith("2") or " onl=" not in ln:
        continue
    parts = ln.split()
    t = parts[0][:8]
    pct = d1 = volt = None
    other = ""
    for i, p in enumerate(parts):
        if p == "bat=":
            try:
                pct = int(parts[i + 1].rstrip("%"))
            except (ValueError, IndexError):
                pct = None
        elif p.startswith("bat=") and p[4:].rstrip("%").isdigit():
            pct = int(p[4:].rstrip("%"))
        elif p.startswith("d1="):
            d1 = int(p[3:], 16)
        elif p.startswith("v=") and p.endswith("mV"):
            volt = int(p[2:-2])
        elif p == "raw=":
            pass
        elif p.startswith("other="):
            other = ln[ln.index("other=") + 6:]
    if pct is not None:
        rows.append((t, pct, d1, volt))
    if other:
        for f in other.split(","):
            f = f.strip()
            if f.startswith("08 0a"):
                events.append((t, f))

print(f"样本 {len(rows)} 条，0x0A 事件帧 {len(events)} 条")
print("\n0x0A 事件帧：")
for t, f in events:
    print(f"  {t}  {f}")

print("\nd1 翻转点：")
prev = None
for t, pct, d1, v in rows:
    if prev is not None and d1 != prev:
        print(f"  {t}  0x{prev:02X} -> 0x{d1:02X}   bat={pct:3d}%  v={v}mV")
    prev = d1

print("\n电量/标志组合分布：")
for (p, d), n in collections.Counter((p, d) for _, p, d, _ in rows).most_common():
    vs = [v for _, pp, dd, v in rows if pp == p and dd == d]
    print(f"  bat={p:3d}%  d1=0x{d:02X}  x{n:3d}   v={min(vs)}~{max(vs)}mV")
