# -*- coding: utf-8 -*-
"""生成「只有锁、没有底板」的图标（顶栏用），透明背景，**含锁体内部的镂空**。

几何与参考图完全一致：
  · 锁环 / 锁体 / 贯穿渐变 = 已知精确几何，直接矢量重建；
  · 锁体内部的镂空 = 从参考图抠出的真实轮廓（沿用 yx01.trace_hole()），
    缩放后按「锁掩码上的洞」扣掉，所以背景透出来。
"""
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))     # 仓库根
ASSETS = os.path.join(ROOT, "assets")
sys.path.insert(0, HERE)
import yx01 as Y                                    # 复用轮廓提取（只跑 trace，不渲染）

BODY = (284, 448, 740, 844)
BODY_R = 66
TH = 68
LEG_L, LEG_R = 400, 624
ARC_CY, ARC_R = 306, 112
LEG_L_Y1 = 520
LEG_R_Y1 = 378

BBOX = (284, 160, 740, 844)
GRAD_T = (98, 155, 252)
GRAD_B = (42, 86, 182)


def render(target_h: int, polys=None, ss: int = 8) -> Image.Image:
    bw = BBOX[2] - BBOX[0]
    bh = BBOX[3] - BBOX[1]
    k = target_h * ss / float(bh)
    w, h = int(round(bw * k)), target_h * ss

    def x(v):
        return (v - BBOX[0]) * k

    def y(v):
        return (v - BBOX[1]) * k

    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    box_r = ARC_R + TH / 2.0
    d.arc([x(512 - box_r), y(ARC_CY - box_r), x(512 + box_r), y(ARC_CY + box_r)],
          180, 360, fill=255, width=int(round(TH * k)))
    d.rectangle([x(LEG_L - TH / 2), y(ARC_CY), x(LEG_L + TH / 2), y(LEG_L_Y1 - TH / 2)], fill=255)
    d.ellipse([x(LEG_L - TH / 2), y(LEG_L_Y1 - TH), x(LEG_L + TH / 2), y(LEG_L_Y1)], fill=255)
    d.rectangle([x(LEG_R - TH / 2), y(ARC_CY), x(LEG_R + TH / 2), y(LEG_R_Y1 - TH / 2)], fill=255)
    d.ellipse([x(LEG_R - TH / 2), y(LEG_R_Y1 - TH), x(LEG_R + TH / 2), y(LEG_R_Y1)], fill=255)
    d.rounded_rectangle([x(BODY[0]), y(BODY[1]), x(BODY[2]), y(BODY[3])],
                        radius=int(round(BODY_R * k)), fill=255)

    # 镂空：只在锁掩码上扣洞（底板/背景从洞里透出来）
    for P in (polys or []):
        if len(P) < 3:
            continue
        d.polygon([(x(px), y(py)) for px, py in P], fill=0)

    col = Image.new("RGBA", (1, h))
    top, bot = BBOX[1], BBOX[3]
    for yy in range(h):
        yy1024 = top + (yy + 0.5) / k
        t = min(1.0, max(0.0, (yy1024 - top) / float(bot - top))) ** 1.1
        col.putpixel((0, yy), tuple(int(GRAD_T[i] + (GRAD_B[i] - GRAD_T[i]) * t)
                                    for i in range(3)) + (255,))

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    img.paste(col.resize((w, h)), (0, 0), m)

    a = np.array(img).astype(np.float64)
    al = a[..., 3:4] / 255.0
    pm = np.concatenate([a[..., :3] * al, a[..., 3:4]], axis=-1)
    small = np.array(Image.fromarray(pm.round().clip(0, 255).astype(np.uint8), "RGBA")
                     .resize((int(round(bw * target_h / float(bh))), target_h),
                             Image.LANCZOS)).astype(np.float64)
    sa = small[..., 3:4] / 255.0
    rgb = np.where(sa > 1e-6, small[..., :3] / np.maximum(sa, 1e-6), 0)
    out = np.concatenate([rgb.clip(0, 255), small[..., 3:4]], axis=-1)
    return Image.fromarray(out.round().astype(np.uint8), "RGBA")


def main() -> int:
    os.makedirs(ASSETS, exist_ok=True)
    polys = [[(float(px), float(py)) for px, py in P] for P in Y.trace_hole()]
    print("镂空轮廓 %d 条，面积 %s"
          % (len(polys), " / ".join("%.0f" % Y.H.area(P) for P in polys)))
    for h in (40, 64, 128):
        img = render(h, polys)
        p = os.path.join(ASSETS, f"yinxia_lock_{h}.png")
        tmp = p + ".tmp.png"
        img.save(tmp)
        os.replace(tmp, p)
        alpha = np.array(img)[..., 3]
        inner = alpha[alpha.shape[0] // 2:, :]
        print("  %-24s %dx%d  透明 %.0f%%  下半透明 %.0f%%（洞）"
              % (os.path.basename(p), img.size[0], img.size[1],
                 100.0 * (alpha == 0).sum() / alpha.size,
                 100.0 * (inner == 0).sum() / inner.size))
    return 0


if __name__ == "__main__":
    sys.exit(main())