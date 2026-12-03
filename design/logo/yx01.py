# -*- coding: utf-8 -*-
"""音匣 logo —— 在参考图的基础上只做「边缘圆滑 / 去锯齿」处理。

做法：
1. 从参考图用亚像素覆盖率(alpha)估算，把锁体内部那道手绘镂空的 0.5 等值线抠出来；
2. 轮廓沿弧长重采样 + 环形高斯平滑（σ≈1.8px，只抹掉手抖/JPEG 台阶，不改形状），再 RDP 简化；
3. 其余部分（圆角底板、锁环、锁体、贯穿渐变）本来就已知精确几何，直接按同一套常量矢量重建；
4. 4 倍超采样渲染后 LANCZOS 降采样 ⇒ 边缘天然抗锯齿，任何尺寸都不再有台阶。
"""
import os
import sys
import math
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hole as H                                        # 复用轮廓提取

S = 4                                                  # 超采样倍数
W = 1024
C = W * S
OUT = os.environ.get("YINXIA_LOGO_OUT", "out")

# ---- 与 v5/v6 完全相同的几何常量（不改动） ----
BODY = (284, 448, 740, 844)
BODY_R = 66
TH = 68
LEG_L, LEG_R = 400, 624
ARC_CY, ARC_R = 306, 112
LEG_L_Y1, LEG_R_Y1 = 520, 378
LOCK_TOP = ARC_CY - ARC_R - TH // 2                    # 160
LOCK_BOT = BODY[3]                                     # 844
TILE_R = 232
TILE = (27, 31, 39)                                    # #1b1f27
GRAD_T = (98, 155, 252)                                # #629bfc
GRAD_B = (42, 86, 182)                                 # #2a56b6


def px(v):
    return int(round(v * S))


def fnt(size, bold=True):
    p = r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc"
    try:
        return ImageFont.truetype(p, size)
    except Exception:
        return ImageFont.load_default()



def save(img, name, **kw):
    """先写临时文件再原子替换：桌面目录偶尔被索引/缩略图进程短暂占用，直接覆盖会 EINVAL。"""
    dst = os.path.join(OUT, name)
    tmp = os.path.join(OUT, "_tmp_" + name)
    img.save(tmp, **kw)
    os.replace(tmp, dst)


# ---------- 1. 抠轮廓 ----------
def trace_hole():
    a = np.array(Image.open(H.SRC).convert("RGB"))
    X0, X1, Y0, Y1 = 300, 730, 470, 820
    al = H.blue_alpha(a, Y0, Y1, X0, X1)
    loops = H.join(H.marching(al, 0.5))
    loops = [np.array([(p[0] + X0, p[1] + Y0) for p in L]) for L in loops]
    loops = [L for L in loops if H.area([tuple(p) for p in L]) > 300]
    loops.sort(key=lambda L: -H.area([tuple(p) for p in L]))
    return loops


def resample(L, step=1.0):
    """沿弧长等距重采样成闭合折线。"""
    P = np.vstack([L, L[:1]])
    d = np.hypot(*np.diff(P, axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(d)])
    total = s[-1]
    n = max(24, int(round(total / step)))
    t = np.linspace(0.0, total, n, endpoint=False)
    x = np.interp(t, s, P[:, 0])
    y = np.interp(t, s, P[:, 1])
    return np.c_[x, y], total


def gauss_smooth(L, sigma=1.8, step=1.0):
    """环形高斯平滑：只抹台阶，不缩形状。"""
    P, total = resample(L, step)
    n = len(P)
    sig = max(0.5, sigma / step)
    rad = int(math.ceil(sig * 3))
    k = np.exp(-0.5 * (np.arange(-rad, rad + 1) / sig) ** 2)
    k /= k.sum()
    out = np.empty_like(P)
    for i in range(n):
        acc = np.zeros(2)
        for j, w in zip(range(-rad, rad + 1), k):
            acc += w * P[(i + j) % n]
        out[i] = acc
    return out


def poly_pts(L):
    return [tuple(p) for p in L]


# ---------- 2. 矢量重建 ----------
def tile_mask():
    m = Image.new("L", (C, C), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, C - 1, C - 1], radius=px(TILE_R), fill=255)
    return m


def lock_mask():
    m = Image.new("L", (C, C), 0)
    d = ImageDraw.Draw(m)
    box_r = ARC_R + TH / 2.0                # PIL 的 arc 线宽向内长 ⇒ 画布半径加半线宽
    d.arc([px(512 - box_r), px(ARC_CY - box_r), px(512 + box_r), px(ARC_CY + box_r)],
          180, 360, fill=255, width=px(TH))
    d.rectangle([px(LEG_L - TH / 2), px(ARC_CY), px(LEG_L + TH / 2), px(LEG_L_Y1 - TH / 2)], fill=255)
    d.ellipse([px(LEG_L - TH / 2), px(LEG_L_Y1 - TH), px(LEG_L + TH / 2), px(LEG_L_Y1)], fill=255)
    d.rectangle([px(LEG_R - TH / 2), px(ARC_CY), px(LEG_R + TH / 2), px(LEG_R_Y1 - TH / 2)], fill=255)
    d.ellipse([px(LEG_R - TH / 2), px(LEG_R_Y1 - TH), px(LEG_R + TH / 2), px(LEG_R_Y1)], fill=255)
    d.rounded_rectangle([px(BODY[0]), px(BODY[1]), px(BODY[2]), px(BODY[3])],
                        radius=px(BODY_R), fill=255)
    return m


def lock_fill():
    col = Image.new("RGBA", (1, C))
    for y in range(C):
        k = min(1.0, max(0.0, (y / S - LOCK_TOP) / (LOCK_BOT - LOCK_TOP)))
        col.putpixel((0, y), tuple(int(GRAD_T[i] + (GRAD_B[i] - GRAD_T[i]) * (k ** 1.1))
                                   for i in range(3)) + (255,))
    return col.resize((C, C))


def build(hole_polys):
    img = Image.new("RGBA", (C, C), (0, 0, 0, 0))
    img.paste(Image.new("RGBA", (C, C), TILE + (255,)), (0, 0), tile_mask())
    # 镂空 = 锁层上的洞（底板要透出来，所以只在「锁的掩码」上扣，不动整图 alpha）
    lm = lock_mask()
    hp = Image.new("L", (C, C), 0)
    d = ImageDraw.Draw(hp)
    for L in hole_polys:
        d.polygon([(px(x), px(y)) for x, y in L], fill=255)
    lm.paste(0, (0, 0), hp)
    img.paste(lock_fill(), (0, 0), lm)
    return img


def downsample(img):
    """预乘 alpha 再缩放，避免透明背景在边缘产生暗/彩色毛边。"""
    a = np.array(img).astype(np.float64)
    al = a[..., 3:4] / 255.0
    pm = np.concatenate([a[..., :3] * al, a[..., 3:4]], axis=-1)
    small = np.array(Image.fromarray(pm.round().clip(0, 255).astype(np.uint8), "RGBA")
                     .resize((W, W), Image.LANCZOS)).astype(np.float64)
    sa = small[..., 3:4] / 255.0
    rgb = np.where(sa > 1e-6, small[..., :3] / np.maximum(sa, 1e-6), 0)
    out = np.concatenate([rgb.clip(0, 255), small[..., 3:4]], axis=-1)
    return Image.fromarray(out.round().astype(np.uint8), "RGBA")


# ---------- 3. 自检 ----------
def compare(big, polys):
    a = np.array(Image.open(H.SRC).convert("RGB")).astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    ref_blue = (b - r > 45) & (b > 110) & (r < 170) & (g < 190)
    out = np.array(big.convert("RGBA")).astype(int)
    mine_blue = out[..., 2] - out[..., 0] > 45
    iou = (ref_blue & mine_blue).sum() / float((ref_blue | mine_blue).sum())
    print("  蓝色区域 IoU = %.4f  (原 %d px / 新 %d px)" % (iou, ref_blue.sum(), mine_blue.sum()))

    ref_dark = (r < 60) & (g < 60) & (b < 60)
    mine_dark = (out[..., 3] > 128) & (out[..., 2] < 90)
    iou2 = (ref_dark & mine_dark).sum() / float((ref_dark | mine_dark).sum())
    print("  深色底板 IoU = %.4f" % iou2)

    for y in (300, 340):
        xs = np.where(mine_blue[y])[0]
        print("  y=%4d 锁环左右外沿 %d / %d（应为 366 / 658）" % (y, xs.min(), xs.max()))

    # 抗锯齿覆盖率：边界上「既不是纯蓝也不是纯底色」的像素占比
    def aa_ratio(rgb, blue):
        edge = np.zeros(blue.shape, bool)
        edge[1:, :] |= blue[1:, :] != blue[:-1, :]
        edge[:, 1:] |= blue[:, 1:] != blue[:, :-1]
        zone = np.zeros(blue.shape, bool)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                zone |= np.roll(np.roll(edge, dy, 0), dx, 1)
        xs = zone & (np.arange(blue.shape[1])[None, :] > 395) & \
             (np.arange(blue.shape[1])[None, :] < 645) & \
             (np.arange(blue.shape[0])[:, None] > 505) & \
             (np.arange(blue.shape[0])[:, None] < 790)
        px = rgb[xs]
        # 纯蓝 ≈ (b-r) 在 120~160；纯底色 (b-r) ≈ 12
        d = px[:, 2] - px[:, 0]
        mid = ((d > 20) & (d < 110)).mean()
        return xs.sum(), mid
    n1, a1 = aa_ratio(a, ref_blue)
    n2, a2 = aa_ratio(out[..., :3], mine_blue)
    print("  镂空边缘的过渡色占比：原图 %.1f%%（%d 点）  优化后 %.1f%%（%d 点）"
          % (a1 * 100, n1, a2 * 100, n2))
    print("  镂空轮廓：%d 个闭合环，面积 %s"
          % (len(polys), " / ".join("%.0f" % H.area(P) for P in polys)))


def previews(big, orig):
    # 对比图：左原图 / 右优化
    cell, pad, lab = 460, 26, 34
    im = Image.new("RGB", (pad * 3 + cell * 2, pad * 2 + cell + lab), (243, 245, 248))
    d = ImageDraw.Draw(im)
    o = orig.convert("RGB").resize((cell, cell), Image.LANCZOS)
    im.paste(o, (pad, pad))
    t = big.resize((cell, cell), Image.LANCZOS)
    im.paste(t, (pad * 2 + cell, pad), t)
    d.text((pad + 4, pad + cell + 8), "参考图（原图）", fill=(60, 68, 80), font=fnt(17))
    d.text((pad * 2 + cell + 4, pad + cell + 8), "优化后（只改锯齿）", fill=(40, 100, 60), font=fnt(17))
    save(im, "对比.png")

    # 放大局部对比（看锯齿）
    zx, zy, zs = 380, 500, 3
    zo = orig.convert("RGB").crop((zx, zy, zx + 260, zy + 300)).resize((260 * 2, 300 * 2), Image.NEAREST)
    zt = big.convert("RGB").crop((zx, zy, zx + 260, zy + 300)).resize((260 * 2, 300 * 2), Image.NEAREST)
    im2 = Image.new("RGB", (560 * 2 + 40, 640), (243, 245, 248))
    im2.paste(zo, (10, 20))
    im2.paste(zt, (580, 20))
    ImageDraw.Draw(im2).text((10, 620), "左=原图 右=优化（2× 放大）", fill=(60, 68, 80), font=fnt(15))
    save(im2, "局部放大对比.png")

    # 多尺寸
    sizes = (128, 96, 64, 48, 32, 24, 16)
    wpx = 24 + sum(s + 12 for s in sizes)
    im3 = Image.new("RGB", (wpx, 210), (243, 245, 248))
    d3 = ImageDraw.Draw(im3)
    x = 20
    for s in sizes:
        t = big.resize((s, s), Image.LANCZOS)
        im3.paste(t, (x, 24 + (128 - s) // 2), t)
        d3.text((x, 170), str(s), fill=(90, 98, 110), font=fnt(13, False))
        x += s + 12
    save(im3, "多尺寸.png")


def svg(polys):
    r = ARC_R
    hole = " ".join(
        "M " + " L ".join("%.1f %.1f" % (x, y) for x, y in P) + " Z" for P in polys)
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>
    <linearGradient id="lock" gradientUnits="userSpaceOnUse"
                    x1="0" y1="{LOCK_TOP}" x2="0" y2="{LOCK_BOT}">
      <stop offset="0" stop-color="#629bfc"/>
      <stop offset="1" stop-color="#2a56b6"/>
    </linearGradient>
    <mask id="bodyHole">
      <rect x="{BODY[0]}" y="{BODY[1]}" width="{BODY[2]-BODY[0]}" height="{BODY[3]-BODY[1]}"
            rx="{BODY_R}" fill="#ffffff"/>
      <path d="{hole}" fill="#000000" fill-rule="evenodd"/>
    </mask>
  </defs>
  <rect width="1024" height="1024" rx="{TILE_R}" fill="#1b1f27"/>
  <path d="M {LEG_L} {LEG_L_Y1} L {LEG_L} {ARC_CY} A {r} {r} 0 0 1 {LEG_R} {ARC_CY} L {LEG_R} {LEG_R_Y1}"
        fill="none" stroke="url(#lock)" stroke-width="{TH}" stroke-linecap="round"/>
  <rect x="{BODY[0]}" y="{BODY[1]}" width="{BODY[2]-BODY[0]}" height="{BODY[3]-BODY[1]}"
        rx="{BODY_R}" fill="url(#lock)" mask="url(#bodyHole)"/>
</svg>
'''


if __name__ == "__main__":
    loops = trace_hole()
    print("抠到 %d 个闭合轮廓：" % len(loops))
    polys = []
    for i, L in enumerate(loops):
        sm = gauss_smooth(L, sigma=3.0)
        rd = H.rdp([tuple(p) for p in sm] + [tuple(sm[0])], 0.3)[:-1]
        polys.append(rd)
        before = H.area([tuple(p) for p in L])
        after = H.area(rd)
        print("  轮廓%d  面积 %.0f → %.0f (%.2f%%)  顶点 %d" %
              (i, before, after, (after / before - 1) * 100, len(rd)))

    big = downsample(build(polys))
    orig = Image.open(H.SRC).convert("RGB")

    save(big, "优化.png")
    white = Image.new("RGBA", (W, W), (255, 255, 255, 255))
    white.alpha_composite(big)
    save(white.convert("RGB"), "优化_白底.png")
    save(big, "参考图_优化.ico",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

    print("\n自检：")
    compare(big, polys)
    previews(big, orig)
    print("\n输出目录:", OUT)