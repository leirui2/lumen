"""生成应用图标：.ico（Windows）/ .icns（macOS）/ .png（Linux）。

用法：python tools/make_icon.py
为保持一致性，与 lumen/app.py 里 QPainter 画的图标同款造型。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "lumen" / "resources"


def draw(size: int, with_base: bool = True):
    """用 Pillow 画：深色圆角底盘 + 光圈环 + 六片叶片刻痕 + 中心亮点。

    加底盘的原因：只有环形时，在浅色底上尚可，但在 Windows 任务栏 / macOS
    Dock 的浅色主题里，环内的透明区域会透出背景，看起来像个缺口。
    """
    from PIL import Image, ImageDraw

    S = size * 4  # 超采样，边缘才干净
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = S / 2.0

    if with_base:
        # 深色圆角方底（与 App 主题同色 #212429）
        pad = S * 0.045
        d.rounded_rectangle([pad, pad, S - pad, S - pad],
                            radius=S * 0.22, fill=(33, 36, 41, 255))

    # 外环（蓝色环带）：用两个同心椭圆做环，但内圈要用底盘色填充，
    # 不能填透明 —— 透明内圈在浅色背景上会显示成白色圆盘。
    base_color = (33, 36, 41, 255)
    r_out = S * 0.34
    r_in = S * 0.22
    d.ellipse([c - r_out, c - r_out, c + r_out, c + r_out], fill=(61, 139, 253, 255))
    d.ellipse([c - r_in, c - r_in, c + r_in, c + r_in],
              fill=base_color if with_base else (0, 0, 0, 0))

    # 光圈叶片：六条径向刻痕
    w = max(2, int(S * 0.020))
    for i in range(6):
        a = math.radians(i * 60 + 15)
        x1, y1 = c + math.cos(a) * S * 0.235, c + math.sin(a) * S * 0.235
        x2, y2 = c + math.cos(a) * S * 0.335, c + math.sin(a) * S * 0.335
        d.line([x1, y1, x2, y2], fill=(33, 36, 41, 235), width=w)

    # 中心亮点
    r_c = S * 0.075
    d.ellipse([c - r_c, c - r_c, c + r_c, c + r_c], fill=(232, 238, 252, 255))

    return im.resize((size, size), Image.LANCZOS)


def main() -> int:
    from PIL import Image

    OUT.mkdir(parents=True, exist_ok=True)

    # 主 PNG（Linux / 通用）
    draw(512).save(OUT / "lumen.png")

    # Windows .ico：多尺寸内嵌
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [draw(s) for s in sizes]
    frames[-1].save(OUT / "lumen.ico", format="ICO",
                    sizes=[(s, s) for s in sizes])
    print(f"ICO 内嵌尺寸: {sizes}")

    # macOS .icns（Pillow 需要 iconutil 或直接写 icns 容器）
    try:
        icns_sizes = [16, 32, 64, 128, 256, 512]
        big = draw(1024)
        big.save(OUT / "lumen.icns", format="ICNS")
        print(f"ICNS 生成完成（源 1024）：{icns_sizes}")
    except Exception as exc:
        print(f"ICNS 生成失败（macOS 构建会在 CI 里用 iconutil 转换）：{exc}")

    for p in sorted(OUT.glob("lumen.*")):
        print(f"{p.name:14} {p.stat().st_size / 1024:8.1f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
