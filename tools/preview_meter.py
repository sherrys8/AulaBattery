"""把任务栏胶囊的各种状态渲染成一张预览图，不启动主程序。

用法：
    python tools/preview_meter.py
产物：
    assets/meter_preview.png
"""

from __future__ import annotations

import os
import sys

from PIL import Image, ImageFont

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import taskbar_meter as tm  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CASES = [
    ("正常 87%", (87, tm.STATE_OK), (64, tm.STATE_OK)),
    ("低电 15%", (15, tm.STATE_OK), (8, tm.STATE_STALE)),
    ("充电中 87%", (87, tm.STATE_CHARGE), (64, tm.STATE_CHARGE)),
    ("充电中 15%", (15, tm.STATE_CHARGE), (15, tm.STATE_CHARGE)),
    ("已充满 100%", (100, tm.STATE_FULL), (100, tm.STATE_FULL)),
    ("仅有线", (None, tm.STATE_WIRED), (None, tm.STATE_WIRED)),
    ("没读数", (None, tm.STATE_OFF), (None, tm.STATE_OFF)),
]


def build(bg: tuple[int, int, int]) -> Image.Image:
    m = tm.TaskbarMeter()
    m._palette = tm.LIGHT
    m._invert = True
    m._scale = 2.0                       # 画大一点，方便看细节
    m._font = tm._load_font(int(tm.FONT_PX * m._scale))

    shots = []
    for _label, kb, ms in CASES:
        m._data["kb"], m._data["ms"] = kb, ms
        shots.append(m._render())

    w = max(s.width for s in shots) + 24
    h = sum(s.height + 12 for s in shots) + 12
    canvas = Image.new("RGBA", (w, h), bg + (255,))
    y = 12
    for s in shots:
        canvas.alpha_composite(s, (12, y))
        y += s.height + 12
    return canvas


def main() -> int:
    light = build((243, 243, 243))
    dark = build((32, 32, 32))
    gap = 24
    out = Image.new("RGBA", (light.width + dark.width + gap,
                             max(light.height, dark.height)),
                    (128, 128, 128, 255))
    out.alpha_composite(light, (0, 0))
    out.alpha_composite(dark, (light.width + gap, 0))
    path = os.path.join(ROOT, "assets", "meter_preview.png")
    out.save(path)
    print("已写入", path, out.size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
