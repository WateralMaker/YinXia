# -*- coding: utf-8 -*-
"""从参考图里以亚像素精度抠出锁体内部「X 形镂空」的轮廓。"""
import os
import numpy as np
from PIL import Image

# 参考图路径：默认取当前目录下的 logo_source.png，可用环境变量覆盖
SRC = os.environ.get("YINXIA_LOGO_SRC", "logo_source.png")
DARK = np.array([27.0, 30.0, 39.0])          # 底板色 / 镂空透出来的色
TOP, BOT = 160.0, 844.0                       # 锁的渐变起止 y
C0 = np.array([98.0, 155.0, 252.0])           # #629bfc
C1 = np.array([42.0, 86.0, 182.0])            # #2a56b6


def blue_alpha(a, y0, y1, x0, x1):
    """在给定窗口内估计「被蓝色覆盖的比例」alpha。"""
    sub = a[y0:y1, x0:x1].astype(np.float64)
    h = sub.shape[0]
    ys = (np.arange(y0, y1) - TOP) / (BOT - TOP)
    ys = np.clip(ys, 0.0, 1.0)[:, None]
    c = C0[None, :] * (1 - ys) + C1[None, :] * ys      # 每行的蓝色
    d = c - DARK[None, :]
    num = ((sub - DARK[None, None, :]) * d[:, None, :]).sum(-1)
    den = (d * d).sum(-1)
    return np.clip(num / den[:, None], 0.0, 1.0)


def marching(alpha, level=0.5):
    """返回 alpha=level 的等值线段列表 [(x1,y1,x2,y2), ...]（像素坐标，网格点为整数）。"""
    h, w = alpha.shape
    a = alpha
    segs = []
    for y in range(h - 1):
        for x in range(w - 1):
            tl, tr = a[y, x], a[y, x + 1]
            br, bl = a[y + 1, x + 1], a[y + 1, x]
            idx = (1 if tl > level else 0) | (2 if tr > level else 0) | \
                  (4 if br > level else 0) | (8 if bl > level else 0)
            if idx in (0, 15):
                continue

            def ex(v1, v2, p1, p2):
                t = (level - v1) / (v2 - v1) if v2 != v1 else 0.5
                return (p1[0] + (p2[0] - p1[0]) * t, p1[1] + (p2[1] - p1[1]) * t)

            T = ex(tl, tr, (x, y), (x + 1, y))
            R = ex(tr, br, (x + 1, y), (x + 1, y + 1))
            B = ex(bl, br, (x, y + 1), (x + 1, y + 1))
            L = ex(tl, bl, (x, y), (x, y + 1))
            table = {
                1: [(L, T)], 2: [(T, R)], 3: [(L, R)], 4: [(R, B)],
                5: [(L, T), (R, B)], 6: [(T, B)], 7: [(L, B)],
                8: [(B, L)], 9: [(B, T)], 10: [(T, R), (B, L)], 11: [(B, R)],
                12: [(R, L)], 13: [(R, T)], 14: [(T, L)], 15: [],
            }
            segs.extend(table[idx])
    return segs


def join(segs, tol=0.01):
    """把线段接成闭合折线。"""
    def key(p):
        return (round(p[0], 3), round(p[1], 3))

    bags = {}
    for s in segs:
        for p in s:
            bags.setdefault(key(p), []).append(s)
    loops, used = [], set()
    for s0 in segs:
        if id(s0) in used:
            continue
        loop = [s0[0], s0[1]]
        used.add(id(s0))
        while True:
            tail = loop[-1]
            nxt = None
            for s in bags.get(key(tail), []):
                if id(s) in used:
                    continue
                nxt = s
                break
            if nxt is None:
                break
            used.add(id(nxt))
            loop.append(nxt[1] if key(nxt[1]) != key(tail) else nxt[0])
        if len(loop) > 8:
            loops.append(loop)
    return loops


def rdp(pts, eps):
    if len(pts) < 3:
        return pts
    p = np.array(pts, dtype=np.float64)
    keep = np.zeros(len(p), dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(p) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = p[i], p[j]
        ab = b - a
        n = np.hypot(*ab)
        seg = p[i + 1:j]
        if n == 0:
            dist = np.hypot(*(seg - a).T)
        else:
            dist = np.abs(np.cross(ab, seg - a)) / n
        k = int(np.argmax(dist))
        if dist[k] > eps:
            keep[i + 1 + k] = True
            stack.append((i, i + 1 + k))
            stack.append((i + 1 + k, j))
    return [tuple(v) for v in p[keep]]


def area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


if __name__ == "__main__":
    a = np.array(Image.open(SRC).convert("RGB"))
    X0, X1, Y0, Y1 = 300, 730, 470, 820
    al = blue_alpha(a, Y0, Y1, X0, X1)
    segs = marching(al, 0.5)
    loops = join(segs)
    loops.sort(key=lambda L: -area([(p[0] + X0, p[1] + Y0) for p in L]))
    print("闭合环数:", len(loops))
    for i, L in enumerate(loops[:4]):
        g = [(p[0] + X0, p[1] + Y0) for p in L]
        s = rdp(g, 0.55)
        print("\n环%d  原始点 %d  简化后 %d  面积 %.0f" % (i, len(g), len(s), area(s)))
        xs = [p[0] for p in s]
        ys = [p[1] for p in s]
        print("   bbox x %.1f..%.1f  y %.1f..%.1f" % (min(xs), max(xs), min(ys), max(ys)))
        print("   顶点:", ", ".join("(%.1f,%.1f)" % p for p in s))