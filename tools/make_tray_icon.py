"""生成托盘图标 tray.ico。

设计约束（踩过的坑）：
  * 纯黑 logo 在深色任务栏上完全看不见 -> 必须带底色反白
  * 底色铺满画布时，在 16px 的托盘里比微信/flclash 那类图标显得更"大"
    -> 图形缩到画布的 78%，四周留透明边，圆角加大

用法：
    python tools/make_tray_icon.py            # 默认 0.78
    python tools/make_tray_icon.py --scale 0.7
"""

from __future__ import annotations

import argparse
import os

from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")

BRAND = (37, 99, 235, 255)      # #2563EB
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
RENDER = 1024                   # 先在大画布上画，再缩下去，边缘才干净


def _white_logo() -> Image.Image:
    """把 logo 变成纯白 + 原始 alpha。"""
    logo = Image.open(os.path.join(ASSETS, "logo.png")).convert("RGBA")
    logo = logo.crop(logo.split()[3].getbbox())
    white = Image.new("RGBA", logo.size, (255, 255, 255, 255))
    white.putalpha(logo.split()[3])
    return white


def layers(scale: float) -> tuple[Image.Image, Image.Image]:
    """背景层和图案层分开返回。

    必须分开缩放：16px 时「蓝底 + 白图案」直接缩下去，图案会和底色糊成
    一片灰白噪点；拆开后可以对图案的 alpha 单独加粗。
    """
    bg = Image.new("RGBA", (RENDER, RENDER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(bg)
    inner = int(RENDER * scale)
    off = (RENDER - inner) // 2
    radius = int(inner * 0.30)          # 更圆的角，视觉上更"轻"
    draw.rounded_rectangle([off, off, off + inner, off + inner],
                           radius=radius, fill=BRAND)

    fg = Image.new("RGBA", (RENDER, RENDER), (0, 0, 0, 0))
    logo = _white_logo()
    w, h = logo.size
    target = int(inner * 0.62)          # 图案别顶到边，留呼吸感
    if w >= h:
        nw, nh = target, max(1, int(h * target / w))
    else:
        nh, nw = target, max(1, int(w * target / h))
    logo = logo.resize((nw, nh), Image.LANCZOS)
    fg.alpha_composite(logo, (RENDER // 2 - nw // 2,
                              RENDER // 2 - nh // 2))
    return bg, fg


def render(bg: Image.Image, fg: Image.Image, size: int) -> Image.Image:
    b = bg.resize((size, size), Image.LANCZOS)
    f = fg.resize((size, size), Image.LANCZOS)
    if size <= 24:
        # 托盘实际就在 16~24px 这一档：把白图案膨胀 1px，否则细线全糊没
        f.putalpha(f.split()[3].filter(ImageFilter.MaxFilter(3)))
    out = b.copy()
    out.alpha_composite(f)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=0.78,
                    help="底色占画布的比例，越小图标看着越小")
    args = ap.parse_args()

    big_bg, big_fg = layers(args.scale)

    frames = [render(big_bg, big_fg, s) for s in SIZES]

    out = os.path.join(ASSETS, "tray.ico")
    frames[-1].save(out, format="ICO",
                    sizes=[(s, s) for s in SIZES],
                    append_images=frames[:-1])
    print(f"已写入 {out}  ({len(SIZES)} 个尺寸, scale={args.scale})")

    # 预览：按托盘真实尺寸并排，深色背景模拟任务栏
    preview = Image.new("RGBA", (420, 120), (32, 32, 32, 255))
    x = 14
    for s in (16, 20, 24, 32, 48):
        im = render(big_bg, big_fg, s)
        preview.alpha_composite(im, (x, 60 - s))
        x += s + 14
    preview = preview.resize((840, 240), Image.NEAREST)
    preview.save(os.path.join(ASSETS, "tray_preview.png"))
    print("已写入 assets/tray_preview.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
