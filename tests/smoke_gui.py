# -*- coding: utf-8 -*-
"""界面自检 —— 不用手点，也能确认列表、进度、转换这条链路是通的。

    python tests/smoke_gui.py [输出截图路径]

做四件事：
  1. 真的把窗口建出来（不进入 mainloop，用 update() 手动泵）
  2. 往列表里加两个真实样本，检查表格行数与计数文字
  3. 点「开始转换」（直接调 start()），跑到结束，检查每行状态都变成「完成」
  4. 检查输出文件确实生成，并把窗口截一张图

样本取自 `E:\\KuGou\\KugouMusic`（不存在就跳过第 2~4 步）。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import yinxia_gui as gui                                   # noqa: E402

# 样本不写死在仓库里：设置 YINXIA_SAMPLES=样本目录，
# 再设置 YINXIA_SAMPLE_FILES=文件名1;文件名2 指定要用的加密音频。
# 不给就跳过"真跑一遍"的那一段，只验界面。
_SAMPLE_DIR = os.environ.get("YINXIA_SAMPLES", "")
_SAMPLE_NAMES = [n for n in os.environ.get("YINXIA_SAMPLE_FILES", "").split(";")
                 if n.strip()]
SAMPLES = ([os.path.join(_SAMPLE_DIR, n) for n in _SAMPLE_NAMES]
           if _SAMPLE_DIR and _SAMPLE_NAMES else [])
PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok]   {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


def pump(app, seconds: float = 0.0) -> None:
    end = time.time() + seconds
    while True:
        app.update()
        if time.time() >= end:
            break
        time.sleep(0.02)


def md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    shot = sys.argv[1] if len(sys.argv) > 1 else ""
    have = [p for p in SAMPLES if os.path.isfile(p)]
    tmp = tempfile.mkdtemp(prefix="yinxia_gui_")
    src_dir = os.path.join(tmp, "in")
    out_dir = os.path.join(tmp, "out")
    os.makedirs(src_dir, exist_ok=True)

    gui._dpi_aware()
    app = gui.App()
    app.cfg["disclaimer_seen"] = True
    pump(app, 0.4)

    check("窗口建起来了", app.winfo_exists() == 1)
    check("列表初始为空", len(app.tree.get_children()) == 0)

    if not have:
        print("  (没有样本，跳过转换相关的检查)")
    else:
        for p in have:
            shutil.copy2(p, src_dir)
        app._add([src_dir])
        pump(app, 0.2)
        rows = app.tree.get_children()
        check(f"列表出现 {len(have)} 行", len(rows) == len(have), str(len(rows)))
        check("计数文字已更新", "个文件" in app.count_label.cget("text"),
              app.count_label.cget("text"))
        check("每行初始状态为「等待」",
              all(app.tree.set(r, "state") == "等待" for r in rows))

        app.out_var.set(out_dir)
        app.keep_var.set(True)
        app.start()
        t0 = time.time()
        while app._worker is not None and time.time() - t0 < 120:
            pump(app, 0.1)
        pump(app, 0.3)

        states = [app.tree.set(r, "state") for r in app.tree.get_children()]
        check("每行都变成「完成」", states and all(s == "完成" for s in states),
              str(states))
        check("进度条跑满",
              float(app.pbar["value"]) == float(app.pbar["maximum"]),
              f"{app.pbar['value']} / {app.pbar['maximum']}")

        outs = []
        for root, _dirs, names in os.walk(out_dir):
            outs += [os.path.join(root, n) for n in names
                     if not n.lower().endswith((".jpg", ".png"))]
        check(f"输出 {len(have)} 个音频文件", len(outs) == len(have),
              str([os.path.basename(o) for o in outs]))
        for o in outs:
            check(f"{os.path.basename(o)} 不为空", os.path.getsize(o) > 100000,
                  str(os.path.getsize(o)))
        want = os.environ.get("YINXIA_EXPECT_MD5", "").strip().lower()
        if want:
            got = [md5(o) for o in outs]
            check("产物 MD5 与预期一致", want in got, str(got))

    if shot:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import shot_gui                                  # noqa: PLC0415
        img, ok, got = shot_gui.capture_window(_top_hwnd(int(app.winfo_id())))
        if img is not None:
            img = img.crop(_client_rect(app, img))
            img.save(shot)
            print(f"  截图已存：{os.path.abspath(shot)}  "
                  f"{img.width}x{img.height}  PrintWindow={bool(ok)}")

    app.destroy()
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n通过 {PASS} 项，失败 {FAIL} 项。")
    return 0 if FAIL == 0 else 1


def _top_hwnd(hwnd: int) -> int:
    """tk 的 winfo_id() 给的是内部窗口，往上找到真正带标题的顶层窗口。"""
    import ctypes
    u = ctypes.windll.user32
    while True:
        parent = u.GetParent(hwnd)
        if not parent:
            return hwnd
        hwnd = parent


def _client_rect(app, img):
    """把窗口边框从截图里裁掉，只留客户区。"""
    import ctypes
    import ctypes.wintypes as wt
    u = ctypes.windll.user32
    hwnd = _top_hwnd(int(app.winfo_id()))
    win, cli = wt.RECT(), wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(win))
    u.GetClientRect(hwnd, ctypes.byref(cli))
    pt = wt.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(pt))
    left = pt.x - win.left
    top = pt.y - win.top
    return (left, top, left + cli.right, top + cli.bottom)


if __name__ == "__main__":
    sys.exit(main())