# -*- coding: utf-8 -*-
"""把界面控件树打印出来 —— 不用看图也能核对布局。

    python tests/dump_layout.py

做三件事：
  1. 直接建出窗口（不进入主循环），把每个可见控件的类、文字、位置、尺寸打出来
  2. 检查同一父容器里的兄弟控件有没有**重叠**
  3. 检查有没有控件**超出窗口右边界或被父容器裁掉**

这样"文字挤在一起"「按钮被切掉」这类问题不必靠眼睛看截图。
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import tkinter as tk                                   # noqa: E402

import yinxia_gui as gui                               # noqa: E402

SKIP_CLASSES = {"Frame", "Canvas", "Toplevel"}
PROBLEMS: list[str] = []


def text_of(w) -> str:
    try:
        return str(w.cget("text"))
    except Exception:
        return ""


def walk(w, depth=0, out=None) -> None:
    out = out if out is not None else []
    cls = w.winfo_class()
    label = text_of(w).replace("\n", "\\n")
    if label or cls not in SKIP_CLASSES:
        out.append((depth, cls, label, w))
    for child in w.winfo_children():
        if child.winfo_class() == "Toplevel":
            continue
        walk(child, depth + 1, out)
    return out


def main() -> int:
    root = gui.App()
    app = root
    root.update_idletasks()
    root.update()

    rows = walk(root)
    print(f"窗口 {root.winfo_width()}x{root.winfo_height()}，控件 {len(rows)} 个\n")
    for depth, cls, label, w in rows:
        if not w.winfo_ismapped():
            continue
        print(f"{'  ' * depth}{cls:<10} "
              f"({w.winfo_x():>4},{w.winfo_y():>4}) "
              f"{w.winfo_width():>4}x{w.winfo_height():<4} {label}")

    # 兄弟控件重叠检查
    # 列表空态提示是**故意**盖在表格上的浮层（place 到中间），不算重叠
    overlay = getattr(app, "empty_hint", None)
    parents: dict[int, list] = {}
    for _depth, _cls, _label, w in rows:
        if not w.winfo_ismapped():
            continue
        if overlay is not None and w is overlay:
            continue
        parents.setdefault(id(w.master), []).append(w)
    for kids in parents.values():
        for i in range(len(kids)):
            for j in range(i + 1, len(kids)):
                a, b = kids[i], kids[j]
                ax, ay = a.winfo_rootx(), a.winfo_rooty()
                bx, by = b.winfo_rootx(), b.winfo_rooty()
                aw, ah = a.winfo_width(), a.winfo_height()
                bw, bh = b.winfo_width(), b.winfo_height()
                if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                    PROBLEMS.append(
                        f"重叠：{a.winfo_class()}「{text_of(a)[:20]}」"
                        f"×{b.winfo_class()}「{text_of(b)[:20]}」")

    # 越界检查（只看直接挂在顶层容器里的）
    for w in root.winfo_children():
        check_clip(w)

    print()
    if PROBLEMS:
        for p in PROBLEMS:
            print("[!]", p)
    else:
        print("没有发现重叠或被裁切的控件。")

    root.destroy()
    return 1 if PROBLEMS else 0


def check_clip(parent) -> None:
    pw, ph = parent.winfo_width(), parent.winfo_height()
    for w in parent.winfo_children():
        if not w.winfo_ismapped():
            continue
        x, y = w.winfo_x(), w.winfo_y()
        ww, wh = w.winfo_width(), w.winfo_height()
        if x + ww > pw + 1 or y + wh > ph + 1:
            name = text_of(w) or w.winfo_class()
            PROBLEMS.append(
                f"越界：{w.winfo_class()}「{name[:20]}」"
                f"右下角 ({x + ww},{y + wh}) 超出父容器 {pw}x{ph}")
        if w.winfo_class() not in ("Frame", "Canvas", "Toplevel"):
            check_clip(w) if not text_of(w) else None


if __name__ == "__main__":
    sys.exit(main())