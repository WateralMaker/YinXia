# -*- coding: utf-8 -*-
"""音匣 —— 图形界面。

只做一件事：把加密音频（.kgm / .kgma / .vpr / .kgg）转成通用格式。
界面不依赖任何第三方控件库，只用 Python 自带的 tkinter。
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from kgcore import __author__, __version__                # noqa: E402
from kgcore import organize, pipeline                    # noqa: E402

# 拖拽：tkdnd 是可选依赖，缺了也不影响其它功能，只是不能拖进来
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _TkBase = TkinterDnD.Tk
    _DND_OK = True
except Exception:                                        # pragma: no cover
    DND_FILES = None
    _TkBase = tk.Tk
    _DND_OK = False

APP_TITLE = "音匣"
APP_VER = f"V{__version__}"
APP_AUTHOR = __author__                      # WateralMaker
GITHUB_USER = "WateralMaker"
GITHUB_REPO = "YinXia"
GITHUB_URL = f"https://github.com/{GITHUB_USER}/{GITHUB_REPO}"
#: 顶栏/关于里显示的短名
GITHUB_NAME = f"{GITHUB_USER}/{GITHUB_REPO}"
#: 顶栏跟随链接的一句短话（用户要求"一定要短"）
STAR_HINT = "点个 star，是我更新的动力"
AFDIAN_USER = "WateralMaker"
AFDIAN_URL = f"https://afdian.com/a/{AFDIAN_USER}"
WIN_MIN_W, WIN_MIN_H = 1040, 700
WIN_DEF_GEOM = "1180x820"
LOG_W_PX = 430           # 日志栏默认宽度（像素）；中间那条分界线可以拖
LOG_W_MIN, LOG_W_MAX = 240, 900
HEAD_LOCK_PX = 40        # 顶栏图标高度（只保留锁、去掉底板）

#: 从流水线那行「    -> 路径  (12.2 MB, 1.1s)」里取体积与耗时
#: （界面状态已改为结构事件，这里只留作日志高亮的备用判据）
_DONE_RE = re.compile(r"\(([\d.]+) MB, ([\d.]+)s\)")

#: 首次启动弹一次；之后从「关于」按钮再打开
ABOUT_TEXT = f"""\
{APP_TITLE} {APP_VER}    ·    正式版

把加密音频（.kgm / .kgma / .vpr / .kgg）转成通用音频格式的小工具。
转换只换容器、不重新编码：采样率、声道、时长都与原文件保持一致。

本程序不做以下任何事情：
· 不联网、不上传任何文件或信息
· 不下载、不搜索、不提供任何音频内容
· 不绕过任何付费、会员或版权保护机制
· 不读取、不记录、不上传账号信息
· 不附带任何音频文件、密钥或样本

使用须知：
· 输出结果请自行核对；对转换结果的完整性、可用性不作任何担保
· 本程序按「现状」提供，使用即表示已了解并接受上述情况
· 因使用本程序产生的一切后果，由使用者自行承担
· 如果这些条件无法接受，请立即停止使用并删除本程序

请仅对**自己有权使用**的文件使用本工具，并遵守当地法律法规与著作权人权益。

作者：{APP_AUTHOR}
GitHub：{GITHUB_NAME}
编写方式：基于 AI 编写

觉得还行的话，麻烦到 GitHub 点个 star —— 那是我继续更新的动力：
{GITHUB_URL}
开源许可：GPL-3.0
"""

#: 支持作者那段话（关于窗口右侧、说明书里各一份）
SUPPORT_TEXT = f"""\
如果这个软件帮你省了点事，
心情又好、想请我喝杯奶茶 ——

扫上面的二维码，或者复制这个链接：
{AFDIAN_URL}

发电的朋友，后续新版本第一时间给你。
"""

#: 首次启动弹一次；之后从「关于」按钮再打开
DISCLAIMER = ABOUT_TEXT


# ---------------------------------------------------------------- 配色

BG = "#1b1f27"
BG2 = "#222833"
BG3 = "#2b3341"
FG = "#e6ebf3"
FG_DIM = "#8b95a6"
ACC = "#4c8bf5"
OK = "#48c78e"
WARN = "#f4a261"
ERR = "#f26d6d"
LINE = "#333c4c"

# ---------------------------------------------------------------- 字号

F_TITLE = ("Microsoft YaHei UI", 18, "bold")
F_META = ("Microsoft YaHei UI", 10)
F_BODY = ("Microsoft YaHei UI", 11)
F_SMALL = ("Microsoft YaHei UI", 10)
F_BTN = ("Microsoft YaHei UI", 11)
F_DOT = ("Microsoft YaHei UI", 13)
F_LOG = ("Consolas", 10)
F_BOLD_S = ("Microsoft YaHei UI", 11, "bold")


# ---------------------------------------------------------------- 配置

def _cfg_path() -> str:
    return os.path.join(HERE, "yinxia_data", "settings.json")


def _load_cfg() -> dict:
    try:
        with open(_cfg_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cfg(cfg: dict) -> None:
    path = _cfg_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def _default_out_dir() -> str:
    """默认输出目录：程序所在目录下的「输出」。"""
    return os.path.join(HERE, "输出")


# ---------------------------------------------------------------- 自绘开关

class Switch(tk.Frame):
    """圆圈开关：实心＝开，空心＝关。点击切换，回调写进变量。"""

    def __init__(self, master, text: str, var: tk.BooleanVar, **kw):
        super().__init__(master, bg=kw.pop("bg", BG2), cursor="hand2")
        self.var = var
        self.dot = tk.Label(self, text="●", bg=self["bg"], fg=ACC, font=F_DOT)
        self.dot.pack(side="left")
        self.label = tk.Label(self, text=text, bg=self["bg"], fg=FG, font=F_BODY)
        self.label.pack(side="left", padx=(5, 0))
        for w in (self, self.dot, self.label):
            w.bind("<Button-1>", self._click)
        self.var.trace_add("write", lambda *_: self._sync())
        self._sync()

    def _click(self, _e=None):
        self.var.set(not self.var.get())

    def _sync(self):
        on = bool(self.var.get())
        self.dot.config(text="●" if on else "○", fg=ACC if on else FG_DIM)
        self.label.config(fg=FG if on else FG_DIM)

    def set_enabled(self, on: bool) -> None:
        cur = "hand2" if on else "arrow"
        self.config(cursor=cur)
        self.dot.config(cursor=cur)
        self.label.config(cursor=cur)


# ---------------------------------------------------------------- 主窗口

class App(_TkBase):
    def __init__(self):
        super().__init__()
        self.cfg = _load_cfg()
        self.title(f"{APP_TITLE} {APP_VER}")
        self.configure(bg=BG)
        self.minsize(WIN_MIN_W, WIN_MIN_H)
        self.geometry(self.cfg.get("window") or WIN_DEF_GEOM)

        self._files: list[organize.Found] = []
        #: 与 _files 一一对应的行 id（下标 = 流水线序号，状态靠它定位）
        self._iids: list[str] = []
        self._elapsed: dict[int, float] = {}     # 已完成行的实测耗时
        self._row_eta: dict[int, str] = {}       # 上一版「预计」文本，避免重复刷新
        self._q: queue.Queue = queue.Queue()
        self._stop_flag = False
        self._worker: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None   # 子进程模式下的转换进程
        self._job_path = ""
        self._t0 = 0.0
        self._done_items = 0
        self._done_bytes = 0                     # 已完成文件的输入字节合计
        self._done_secs = 0.0
        self._cur_idx = 0
        self._total = 0
        self._log_w = LOG_W_PX
        self._drag_x = 0
        self._drag_w0 = LOG_W_PX

        self._init_style()
        self._init_icon()
        self._build()
        self._restore()
        self._enable_dnd()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(60, self._pump)
        # 每次启动都弹出「关于」（用户 2026-12-03 要求）；左上角「关于」按钮随时可再看
        self.after(260, self._show_disclaimer)

    # ------------------------------------------------------------ 外观

    def _init_icon(self) -> None:
        """窗口与任务栏图标；图片缺失时静默跳过，不影响其它功能。"""
        self._icon = None
        for name in ("yinxia_32.png", "yinxia_16.png"):
            try:
                self._icon = tk.PhotoImage(file=os.path.join(_asset_dir(), name))
                self.iconphoto(True, self._icon)
                return
            except Exception:
                self._icon = None

    def _init_style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("TProgressbar", troughcolor=BG3, background=ACC,
                     bordercolor=BG3, lightcolor=ACC, darkcolor=ACC,
                     thickness=12)
        st.configure("TSeparator", background=LINE)
        st.configure("Files.Treeview",
                     background=BG2, fieldbackground=BG2, foreground=FG,
                     bordercolor=BG2, lightcolor=BG2, darkcolor=BG2,
                     rowheight=30, borderwidth=0, font=F_BODY)
        st.map("Files.Treeview",
               background=[("selected", BG3)], foreground=[("selected", FG)])
        st.configure("Files.Treeview.Heading",
                     background=BG2, foreground=FG_DIM, borderwidth=0,
                     relief="flat", padding=(10, 6), font=F_SMALL)
        st.map("Files.Treeview.Heading", background=[("active", BG3)])

        # 滚动条：Tk 的经典 Scrollbar 在 Windows 上会被系统主题接管，settle 不了颜色
        # （用户实测「还是白的」）⇒ 改用 ttk + clam，并去掉两端箭头，只留拇指。
        try:
            st.layout("Files.Vertical.TScrollbar", [
                ("Vertical.Scrollbar.trough", {
                    "sticky": "ns",
                    "children": [("Vertical.Scrollbar.thumb",
                                  {"expand": "1", "sticky": "nswe"})],
                }),
            ])
        except tk.TclError:
            pass
        st.configure("Files.Vertical.TScrollbar",
                     background=BG3, troughcolor=BG2, bordercolor=BG2,
                     lightcolor=BG3, darkcolor=BG3, arrowcolor=FG_DIM,
                     borderwidth=0, relief="flat", width=12, arrowsize=12)
        st.map("Files.Vertical.TScrollbar",
               background=[("pressed", ACC), ("active", "#3d4a60")],
               lightcolor=[("pressed", ACC), ("active", "#3d4a60")],
               darkcolor=[("pressed", ACC), ("active", "#3d4a60")])

    def _btn(self, master, text, cmd, kind="normal", width=0):
        colors = {
            "normal": (BG3, FG),
            "accent": (ACC, "#ffffff"),
            "ghost": (BG2, FG_DIM),
        }
        bg, fg = colors.get(kind, colors["normal"])
        b = tk.Label(master, text=text, bg=bg, fg=fg, cursor="hand2",
                     padx=16, pady=7, font=F_BTN)
        if width:
            b.configure(width=width)
        b.bind("<Button-1>", lambda _e: cmd())
        b.bind("<Enter>", lambda _e: b.config(bg=self._lighten(bg)))
        b.bind("<Leave>", lambda _e: b.config(bg=bg))
        return b

    @staticmethod
    def _lighten(color: str, step: int = 14) -> str:
        r = min(255, int(color[1:3], 16) + step)
        g = min(255, int(color[3:5], 16) + step)
        b = min(255, int(color[5:7], 16) + step)
        return f"#{r:02x}{g:02x}{b:02x}"

    # ------------------------------------------------------------ 布局

    def _build(self):
        root = tk.Frame(self, bg=BG)
        root.pack(fill="both", expand=True, padx=20, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(6, weight=1)

        # 第 1 行：图标 + 标题 + 版本 + 作者 + 置顶 + 关于
        head = tk.Frame(root, bg=BG)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(5, weight=1)
        # 图标：只有锁、没有底板，高度略大于标题字
        self._head_pic = None
        try:
            self._head_pic = tk.PhotoImage(
                file=os.path.join(_asset_dir(), f"yinxia_lock_{HEAD_LOCK_PX}.png"))
            tk.Label(head, image=self._head_pic, bg=BG, bd=0
                     ).grid(row=0, column=0, sticky="w", padx=(0, 12))
        except Exception:
            tk.Label(head, text="♪", bg=BG, fg=ACC, font=F_TITLE
                     ).grid(row=0, column=0, sticky="w", padx=(0, 12))
        tk.Label(head, text=APP_TITLE, bg=BG, fg=FG, font=F_TITLE
                 ).grid(row=0, column=1, sticky="w", padx=(0, 12))
        tk.Label(head, text=APP_VER, bg=BG, fg=FG_DIM, font=F_META
                 ).grid(row=0, column=2, sticky="w")
        self.gh_label = tk.Label(head, text=f"GitHub：{GITHUB_NAME}", bg=BG,
                                 fg=ACC, font=F_META, cursor="hand2")
        self.gh_label.grid(row=0, column=3, sticky="w")
        self.gh_label.bind("<Button-1>", self._open_github)
        self.gh_label.bind("<Enter>", lambda _e: self.gh_label.config(fg=FG))
        self.gh_label.bind("<Leave>", lambda _e: self.gh_label.config(fg=ACC))
        self.star_label = tk.Label(head, text=STAR_HINT, bg=BG, fg=FG_DIM,
                                   font=F_META, cursor="hand2")
        self.star_label.grid(row=0, column=4, sticky="w", padx=(12, 0))
        self.star_label.bind("<Button-1>", self._open_github)
        self.star_label.bind("<Enter>",
                             lambda _e: self.star_label.config(fg=ACC))
        self.star_label.bind("<Leave>",
                             lambda _e: self.star_label.config(fg=FG_DIM))
        self.topmost_var = tk.BooleanVar(value=bool(self.cfg.get("topmost", False)))
        self.topmost_var.trace_add("write", lambda *_: self._apply_topmost())
        Switch(head, "窗口置顶", self.topmost_var, bg=BG).grid(row=0, column=6)
        self._btn(head, "关于", self._show_disclaimer, "ghost"
                  ).grid(row=0, column=7, padx=(16, 0))

        ttk.Separator(root, orient="horizontal").grid(
            row=1, column=0, sticky="ew", pady=(14, 10))

        # 第 2 行：添加 / 清空 / 计数
        bar = tk.Frame(root, bg=BG)
        bar.grid(row=2, column=0, sticky="ew")
        self._btn(bar, "添加文件", self.add_files).pack(side="left")
        self._btn(bar, "添加文件夹", self.add_folder).pack(side="left", padx=(10, 0))
        self._btn(bar, "清空列表", self.clear_files, "ghost"
                  ).pack(side="left", padx=(10, 0))
        self.count_label = tk.Label(bar, text="0 个文件，共 0.00 GB", bg=BG,
                                    fg=FG_DIM, font=F_BODY)
        self.count_label.pack(side="left", padx=(20, 0))

        # 第 3 行：输出目录
        row = tk.Frame(root, bg=BG)
        row.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        row.columnconfigure(1, weight=1)
        tk.Label(row, text="输出目录", bg=BG, fg=FG_DIM, width=10, anchor="w",
                 font=F_BODY).grid(row=0, column=0)
        self.out_var = tk.StringVar()
        self._entry(row, self.out_var).grid(row=0, column=1, sticky="ew", ipady=4)
        self._btn(row, "选择", self.pick_out, "ghost").grid(row=0, column=2, padx=(10, 0))

        # 第 4 行：Kugo 位置（只有 .kgg 缺密钥时才用到）
        crow = tk.Frame(root, bg=BG)
        crow.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        crow.columnconfigure(1, weight=1)
        tk.Label(crow, text="Kugo位置", bg=BG, fg=FG_DIM, width=10, anchor="w",
                 font=F_BODY).grid(row=0, column=0)
        self.exe_var = tk.StringVar()
        self._entry(crow, self.exe_var).grid(row=0, column=1, sticky="ew", ipady=4)
        cbtns = tk.Frame(crow, bg=BG)
        cbtns.grid(row=0, column=2, padx=(10, 0))
        self._btn(cbtns, "选择", self.pick_exe, "ghost").pack(side="left")
        self._btn(cbtns, "自动识别", self.autofind_exe,
                  "ghost").pack(side="left", padx=(10, 0))
        tk.Label(crow,
                 text="只有 .kgg 文件才需客户端，解密 .kgg 时请勿操控电脑，其余目前不需要",
                 bg=BG, fg="#6f7d92", anchor="w", font=F_SMALL, justify="left"
                 ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # 第 5 行：四个开关 + 无损说明
        opts = tk.Frame(root, bg=BG)
        opts.grid(row=5, column=0, sticky="ew", pady=(14, 0))
        # 默认值随版本变过两次，老配置文件里存的是旧默认，做一次性迁移，
        # 否则用户看到的还是旧状态：
        #   0.1.4：两个分文件夹默认关、保留源文件默认开
        #   0.1.7：封面开关改名「另存封面」，默认关（产物与曲库记录逐字节一致）
        try:
            ver = int(self.cfg.get("cfg_ver", 1))
        except (TypeError, ValueError):
            ver = 1
        if ver < 3:
            if ver < 2:
                self.cfg.update({"by_singer": False, "by_album": False,
                                 "keep_original": True})
            self.cfg.update({"keep_cover": False, "cfg_ver": 3})
            _save_cfg(self.cfg)
        self.singer_var = tk.BooleanVar(value=bool(self.cfg.get("by_singer", False)))
        self.album_var = tk.BooleanVar(value=bool(self.cfg.get("by_album", False)))
        self.keep_var = tk.BooleanVar(value=bool(self.cfg.get("keep_original", True)))
        self.cover_var = tk.BooleanVar(value=bool(self.cfg.get("keep_cover", False)))
        for i, (text, var) in enumerate((
            ("按歌手分文件夹", self.singer_var),
            ("按专辑分文件夹", self.album_var),
            ("另存封面", self.cover_var),
            ("保留源文件", self.keep_var),
        )):
            Switch(opts, text, var, bg=BG).grid(row=0, column=i,
                                                padx=(0, 34), sticky="w")

        tk.Label(opts, text="无损转换：只换容器、不重新编码，"
                            "采样率 / 声道 / 时长保持原样（写完自动自检）",
                 bg=BG, fg="#6f7d92", anchor="w", font=F_SMALL
                 ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(12, 0))

        # 第 5 行：进度 + 文件列表（+ 可选日志）
        body = tk.Frame(root, bg=BG)
        body.grid(row=6, column=0, sticky="nsew", pady=(14, 0))
        body.columnconfigure(0, weight=1)     # 列表吃掉全部多余宽度
        body.columnconfigure(2, weight=0)     # 日志宽度由 _log_w 决定（可拖）
        body.rowconfigure(1, weight=1)

        prog = tk.Frame(body, bg=BG)
        prog.grid(row=0, column=0, columnspan=3, sticky="ew")
        # 进度条只占 2/3，右边 1/3 全留给预计时长：原来给时长留的是死宽度
        # （17 个字符），预计文字一变长就被裁掉，看着像被顶出界面。
        prog.columnconfigure(0, weight=2)
        prog.columnconfigure(1, weight=1)
        self.pbar = ttk.Progressbar(prog, mode="determinate", maximum=1000)
        self.pbar.grid(row=0, column=0, sticky="ew")
        self.eta_label = tk.Label(prog, text="尚未开始", bg=BG, fg=FG_DIM,
                                  font=F_SMALL, anchor="e", justify="right")
        self.eta_label.grid(row=0, column=1, sticky="e", padx=(12, 0))

        # 左：待处理文件（删除 / 文件 / 状态 / 预计 / 大小）
        tbox = tk.Frame(body, bg=BG2, highlightthickness=1,
                        highlightbackground=LINE, highlightcolor=LINE)
        tbox.grid(row=1, column=0, sticky="nsew", pady=(12, 0))
        tbox.columnconfigure(0, weight=1)
        tbox.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(tbox, style="Files.Treeview", show="headings",
                                 columns=("del", "name", "state", "eta",
                                          "gap", "size", "pad"),
                                 selectmode="browse")
        self.tree.heading("del", text="", anchor="center")
        self.tree.heading("name", text="文件", anchor="w")
        self.tree.heading("state", text="状态", anchor="center")
        self.tree.heading("eta", text="预计", anchor="center")
        self.tree.heading("gap", text="", anchor="center")
        self.tree.heading("size", text="大小", anchor="center")
        self.tree.heading("pad", text="", anchor="center")
        self.tree.column("del", width=40, minwidth=40, stretch=False, anchor="center")
        self.tree.column("name", width=280, minwidth=160, stretch=True, anchor="w")
        self.tree.column("state", width=104, minwidth=96, stretch=False, anchor="center")
        self.tree.column("eta", width=100, minwidth=96, stretch=False, anchor="center")
        self.tree.column("gap", width=26, minwidth=26, stretch=False, anchor="center")
        self.tree.column("size", width=124, minwidth=112, stretch=False, anchor="center")
        self.tree.column("pad", width=18, minwidth=18, stretch=False, anchor="center")
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=6)
        self.tsb = ttk.Scrollbar(tbox, orient="vertical",
                                 command=self.tree.yview,
                                 style="Files.Vertical.TScrollbar")
        self.tsb.grid(row=0, column=1, sticky="ns", padx=(10, 8), pady=6)
        self.tree.configure(yscrollcommand=self.tsb.set)
        self.tree.tag_configure("ok", foreground=OK)
        self.tree.tag_configure("err", foreground=ERR)
        self.tree.tag_configure("cur", foreground=ACC)
        self.tree.tag_configure("wait", foreground=FG_DIM)
        self.tree.tag_configure("skip", foreground=WARN)
        self.tree.tag_configure("hover", background=BG3)
        # 列表空着的时候在中间铺一层提示；有行就自动藏起来
        self.empty_hint = tk.Label(
            tbox, bg=BG2, fg="#5d6a7d", font=F_SMALL, justify="center",
            text="把加密音频拖进来，或点「添加文件 / 添加文件夹」\n"
                 "支持 .kgg　.kgma　.kgm　.vpr")
        self.empty_hint.place(relx=0.5, rely=0.5, anchor="center")
        # 每行的"底色标签"单独记一份，悬停时叠加 hover 标签、移开时还原
        self._hover_base: dict[str, str] = {}
        self._hover_iid = None
        # 「×」变红：Treeview 只能按行上色，所以用一个小标签盖在那格上
        self.x_hint = tk.Label(tbox, text="×", bg=BG3, fg=ERR, bd=0,
                               font=F_BODY, takefocus=0)
        self._x_geo = None
        self._x_iid = None
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-1>", self._reveal_row)
        self.x_hint.bind("<Button-1>", self._on_x_click)
        self.tree.bind("<Motion>", self._on_tree_motion)
        self.tree.bind("<Enter>", self._on_tree_motion)
        # 悬停状态改用「定时读指针绝对坐标」：红色 × 是从上面盖一个小标签实现的，
        # 标签一出现指针就落到了它身上，Tk 会给列表发 <Leave>；只靠事件的话
        # 鼠标一停住浮层就自己消失（0.1.4 的毛病）。轮询不看事件顺序，停住也稳。
        self.after(90, self._poll_hover)

        # 中：分界线（按住左右拖 = 改日志栏宽度）
        self.divider = tk.Frame(body, bg=LINE, width=5, cursor="sb_h_double_arrow")
        self.divider.grid(row=1, column=1, sticky="ns", pady=(12, 0), padx=(8, 8))
        self.divider.bind("<Button-1>", self._drag_press)
        self.divider.bind("<B1-Motion>", self._drag_move)
        self.divider.bind("<Enter>", lambda _e: self.divider.config(bg=ACC))
        self.divider.bind("<Leave>", lambda _e: self.divider.config(bg=LINE))

        # 右：日志（定宽容器，默认隐藏，由「查看详情」切换）
        self.logwrap = tk.Frame(body, bg=BG, width=self._log_w)
        self.logwrap.grid(row=1, column=2, sticky="nsew", pady=(12, 0))
        self.logwrap.grid_propagate(False)
        self.logwrap.rowconfigure(0, weight=1)
        self.logwrap.columnconfigure(0, weight=1)
        box = tk.Frame(self.logwrap, bg=BG2, highlightthickness=1,
                       highlightbackground=LINE, highlightcolor=LINE)
        box.grid(row=0, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.logbox = box
        self.log = tk.Text(box, bg=BG2, fg=FG, bd=0, wrap="none",
                           insertbackground=FG, padx=12, pady=10,
                           width=1, font=F_LOG, state="disabled")
        self.log.grid(row=0, column=0, sticky="nsew")
        self.logsb = ttk.Scrollbar(box, command=self.log.yview,
                                   style="Files.Vertical.TScrollbar")
        self.logsb.grid(row=0, column=1, sticky="ns", padx=(6, 4), pady=4)
        self.log.configure(yscrollcommand=self.logsb.set)
        self.log.tag_configure("dim", foreground=FG_DIM)
        self.log.tag_configure("ok", foreground=OK)
        self.log.tag_configure("err", foreground=ERR)
        self.log.tag_configure("warn", foreground=WARN)
        self.log.tag_configure("acc", foreground=ACC)
        self.logwrap.grid_remove()      # 默认只显示列表
        self.divider.grid_remove()

        # 第 6 行：底部按钮
        foot = tk.Frame(root, bg=BG)
        foot.grid(row=7, column=0, sticky="ew", pady=(14, 0))
        self.start_btn = self._btn(foot, "开始转换", self.start, "accent")
        self.start_btn.configure(padx=26, pady=9)
        self.start_btn.pack(side="left")
        self.stop_btn = self._btn(foot, "停止", self.stop, "ghost")
        self.stop_btn.pack(side="left", padx=(10, 0))
        self._btn(foot, "打开输出目录", self.open_out, "ghost"
                  ).pack(side="left", padx=(10, 0))
        self.detail_btn = self._btn(foot, "查看日志", self._toggle_log, "ghost")
        self.detail_btn.pack(side="left", padx=(10, 0))
        self.afdian_label = tk.Label(foot, text=f"爱发电：{AFDIAN_USER}",
                                     bg=BG, fg=FG_DIM, font=F_SMALL,
                                     cursor="hand2")
        self.afdian_label.pack(side="right")
        self.afdian_label.bind("<Button-1>", self._open_afdian)
        self.afdian_label.bind("<Enter>",
                               lambda _e: self.afdian_label.config(fg=ACC))
        self.afdian_label.bind("<Leave>",
                               lambda _e: self.afdian_label.config(fg=FG_DIM))
        self.foot_star = tk.Label(foot, text="·  求个 star", bg=BG,
                                   fg=FG_DIM, font=F_SMALL, cursor="hand2")
        self.foot_star.pack(side="right", padx=(0, 10))
        self.foot_star.bind("<Button-1>", self._open_github)
        self.foot_star.bind("<Enter>",
                            lambda _e: self.foot_star.config(fg=ACC))
        self.foot_star.bind("<Leave>",
                            lambda _e: self.foot_star.config(fg=FG_DIM))

    def _entry(self, master, var: tk.StringVar):
        return tk.Entry(master, textvariable=var, bg=BG2, fg=FG, bd=0,
                        insertbackground=FG, font=("Microsoft YaHei UI", 10),
                        highlightthickness=1, highlightbackground=LINE,
                        highlightcolor=ACC, relief="flat")

    # ------------------------------------------------------------ 状态

    def _restore(self):
        self.out_var.set(self.cfg.get("out_dir") or _default_out_dir())
        self.exe_var.set(self.cfg.get("player_exe") or "")
        self._log(f"就绪。把加密音频（.kgm / .kgma / .vpr / .kgg）加进来，"
                  f"点「开始转换」。", "dim")
        self._log("提示：.kgm / .kgma / .vpr 的密钥就在文件里，完全离线；"
                  ".kgg 的密钥在本机曲库里，库里没有时会拉起客户端取一次。", "dim")
        self._sweep_stale_cfg()
        self._apply_topmost()

    def _sweep_stale_cfg(self) -> None:
        """老版本存过「关联程序」与「重命名」两个开关，现在没有了，顺手清掉。"""
        dead = [k for k in ("kugou_exe", "rename") if k in self.cfg]
        for k in dead:
            self.cfg.pop(k, None)
        if dead:
            _save_cfg(self.cfg)

    def _apply_topmost(self):
        try:
            self.attributes("-topmost", bool(self.topmost_var.get()))
        except tk.TclError:
            pass

    def _on_close(self):
        if self._worker and self._worker.is_alive():
            if not messagebox.askyesno("正在转换", "还在转换中，确定要退出吗？"):
                return
            self._stop_flag = True
            self._kill_proc()
        self._save()
        self.destroy()

    def _save(self):
        cfg = dict(self.cfg)
        cfg.update({
            "out_dir": self.out_var.get().strip(),
            "by_singer": bool(self.singer_var.get()),
            "by_album": bool(self.album_var.get()),
            "keep_original": bool(self.keep_var.get()),
            "keep_cover": bool(self.cover_var.get()),
            "player_exe": self.exe_var.get().strip(),
            "topmost": bool(self.topmost_var.get()),
            "window": self.geometry(),
        })
        self.cfg = cfg
        _save_cfg(cfg)

    def _show_disclaimer(self):
        win = tk.Toplevel(self)
        win.title(f"关于 {APP_TITLE}")
        win.configure(bg=BG)
        win.transient(self)
        win.resizable(False, False)
        box = tk.Frame(win, bg=BG)
        box.pack()
        tk.Label(box, text=ABOUT_TEXT, bg=BG, fg=FG, justify="left",
                 font=F_BODY, padx=26, pady=20).pack(side="left", anchor="n")

        side = tk.Frame(box, bg=BG, padx=22, pady=20)
        side.pack(side="left", anchor="n")
        tk.Label(side, text="请我喝杯奶茶", bg=BG, fg=FG,
                 font=F_BOLD_S).pack(anchor="w", pady=(0, 10))
        qr = None
        for name in ("afdian_qr_220.png", "afdian_qr.png"):
            try:
                qr = tk.PhotoImage(file=os.path.join(_asset_dir(), name))
                break
            except Exception:
                qr = None
        if qr is not None:
            self._qr_pic = qr                    # 防止被 GC 回收
            pad = tk.Frame(side, bg="#ffffff", padx=6, pady=6)
            pad.pack(anchor="w")
            tk.Label(pad, image=qr, bg="#ffffff", bd=0).pack()
        link = tk.Label(side, text=AFDIAN_URL, bg=BG, fg=ACC, font=F_SMALL,
                        cursor="hand2")
        link.pack(anchor="w", pady=(10, 0))
        link.bind("<Button-1>", self._open_afdian)
        tk.Label(side, text=SUPPORT_TEXT, bg=BG, fg=FG_DIM, justify="left",
                 font=F_SMALL).pack(anchor="w", pady=(8, 0))

        ok = self._btn(win, "我明白了", win.destroy, "accent")
        ok.pack(pady=(0, 16))
        win.grab_set()

    # ------------------------------------------------------------ 列表

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="选择音频文件",
            filetypes=[("加密音频", "*.kgm *.kgma *.kgg *.vpr"),
                       ("所有文件", "*.*")],
        )
        if paths:
            self._add(list(paths))

    def add_folder(self):
        d = filedialog.askdirectory(title="选择文件夹")
        if d:
            self._add([d])

    def _add(self, paths: list[str]):
        found = organize.scan(paths)
        have = {os.path.normcase(os.path.abspath(f.path)) for f in self._files}
        added = 0
        for f in found:
            key = os.path.normcase(os.path.abspath(f.path))
            if key in have:
                continue
            have.add(key)
            self._files.append(f)
            self._row_add(f)
            added += 1
        if not added:
            self._log("这些位置里没有新的可处理文件"
                      "（支持 .kgm / .kgma / .vpr / .kgg）。", "warn")
            return
        self._log(f"已加入 {added} 个文件。", "dim")
        self._refresh_count()

    # ------------------------------------------------------------ 拖拽

    def _enable_dnd(self) -> None:
        """把窗口和列表都注册成投放目标；tkdnd 缺失时静默跳过。"""
        if not _DND_OK:
            return
        for w in (self, self.tree):
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:
                pass

    def _on_drop(self, ev) -> None:
        try:
            paths = [str(p) for p in self.tk.splitlist(ev.data)]
        except Exception:
            paths = []
        if paths:
            self._add(paths)

    def clear_files(self):
        if not self._files:
            return
        if self._worker and self._worker.is_alive():
            messagebox.showinfo("正在转换", "先停下来再清空列表。")
            return
        self._files.clear()
        self._iids.clear()
        self._elapsed.clear()
        self._row_eta.clear()
        self.tree.delete(*self.tree.get_children())
        self._refresh_count()
        self._log("列表已清空。", "dim")

    # ------------------------------------------------------------ 列表控件

    def _row_add(self, f: organize.Found) -> None:
        """把一条待处理文件挂到列表上；状态从「等待」开始。"""
        bn = os.path.basename(f.path)
        iid = self.tree.insert("", "end", tags=("wait",),
                               values=("×", bn, "等待", "—", "",
                                       organize.human_size(f.size), ""))
        self._iids.append(iid)
        self._hover_base[iid] = "wait"

    def _row_state(self, idx: int, text: str, tag: str,
                   eta: str | None = None) -> None:
        """按下标改一行的状态 / 预计（下标与 _files 一一对应）。"""
        if not (0 <= idx < len(self._iids)):
            return
        iid = self._iids[idx]
        try:
            cur = list(self.tree.item(iid, "values"))
            if len(cur) < 7:
                return
            cur[2] = text
            if eta is not None:
                cur[3] = eta
                self._row_eta[idx] = eta
            self._hover_base[iid] = tag
            self.tree.item(iid, values=tuple(cur),
                           tags=(tag, "hover") if iid == self._hover_iid else (tag,))
        except tk.TclError:
            pass

    def _on_tree_click(self, ev):
        """点第一列的「×」= 只删这一行。"""
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return None
        if self.tree.identify_column(ev.x) != "#1":
            return None
        iid = self.tree.identify_row(ev.y)
        if iid:
            self._delete_row(iid)
        return "break"

    def _set_hover(self, iid: str) -> None:
        """整行浅色高亮跟着鼠标走（不影响状态颜色）。"""
        if iid == self._hover_iid:
            return
        prev = self._hover_iid
        if prev and self.tree.exists(prev):
            try:
                self.tree.item(prev, tags=(self._hover_base.get(prev, "wait"),))
            except tk.TclError:
                pass
        self._hover_iid = iid or None
        if self._hover_iid and self.tree.exists(self._hover_iid):
            base = self._hover_base.get(self._hover_iid, "wait")
            try:
                self.tree.item(self._hover_iid, tags=(base, "hover"))
            except tk.TclError:
                pass

    def _hide_x(self) -> None:
        self._x_iid = None
        if self.x_hint.place_info():
            self.x_hint.place_forget()

    def _show_x(self, iid: str) -> None:
        """把红色 × 盖在「删除」那一格上（位置用列表内坐标换算）。"""
        bb = self.tree.bbox(iid, "del")
        if not bb:
            self._hide_x()
            return
        x, y, w, h = bb
        geo = (x, y, w, h, self.tree.winfo_x(), self.tree.winfo_y())
        if self._x_geo == geo and self.x_hint.place_info():
            return                      # 同一格且没挪位置，不动（避免反复 place 闪）
        self.x_hint.place(x=x + self.tree.winfo_x(), y=y + self.tree.winfo_y(),
                          width=w, height=h)
        self.x_hint.lift()
        self._x_geo = geo
        self._x_iid = iid

    def _hover_at(self, px: int, py: int) -> None:
        """按指针的屏幕绝对坐标刷新悬停态（窗口外 / 列表外一律清空）。"""
        try:
            tx, ty = self.tree.winfo_rootx(), self.tree.winfo_rooty()
            tw, th = self.tree.winfo_width(), self.tree.winfo_height()
            if not (0 <= px - tx < tw and 0 <= py - ty < th):
                self._set_hover("")
                self._hide_x()
                return
            x, y = px - tx, py - ty
            region = self.tree.identify_region(x, y)
            iid = self.tree.identify_row(y) if region in ("cell", "tree") else ""
            self._set_hover(iid)
            if iid and region == "cell" and self.tree.identify_column(x) == "#1":
                self._show_x(iid)
            else:
                self._hide_x()
        except tk.TclError:
            self._set_hover("")
            self._hide_x()

    def _poll_hover(self) -> None:
        """每 90ms 读一次指针位置；指针停着不动也能保持正确状态。

        ★ 先续期、再干活：一旦干活时抛一次 TclError（窗口正在布局/销毁），
        链子会永久断掉，悬停就退化成「只有动鼠标才更新」——0.1.4 的那种观感。
        """
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.after(90, self._poll_hover)
        try:
            self._hover_at(*self.winfo_pointerxy())
        except tk.TclError:
            pass

    def _on_x_click(self, _ev=None):
        """点红色 × 时，点击其实落在浮层标签上，这里代为删行。"""
        iid = self._x_iid
        if iid and iid in self._iids:
            self._delete_row(iid)
        return "break"

    def _on_tree_motion(self, ev):
        """鼠标一动就立刻跟上，不用等下一次轮询。"""
        self._hover_at(ev.x_root, ev.y_root)

    def _delete_row(self, iid: str) -> None:
        """从列表里删掉一行（同时从待处理队列里摘掉）。"""
        if self._worker and self._worker.is_alive():
            messagebox.showinfo("正在转换", "先停下来再删。", parent=self)
            return
        if iid not in self._iids:
            return
        idx = self._iids.index(iid)
        self._iids.pop(idx)
        self._files.pop(idx)
        self._elapsed.clear()
        self._row_eta.clear()
        self.tree.delete(iid)
        self._hide_x()
        self._refresh_count()

    def _reveal_row(self, _e=None) -> None:
        """双击一行 —— 在资源管理器里定位到它（不阻塞界面）。"""
        sel = self.tree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid not in self._iids:
            return
        path = os.path.abspath(self._files[self._iids.index(iid)].path)
        try:
            subprocess.Popen(["explorer", f"/select,{path}"], close_fds=True)
        except OSError as e:
            self._log(f"打不开文件夹：{e}", "err")

    def _sync_empty_hint(self) -> None:
        """列表有行就藏起空态提示，没有就铺回来。"""
        try:
            if self._iids:
                self.empty_hint.place_forget()
            else:
                self.empty_hint.place(relx=0.5, rely=0.5, anchor="center")
        except (AttributeError, tk.TclError):
            pass

    def _refresh_count(self):
        n = len(self._files)
        size = sum(f.size for f in self._files)
        gb = size / (1024 ** 3)
        self.count_label.config(
            text=f"{n} 个文件，共 {gb:.2f} GB" if gb >= 0.01
            else f"{n} 个文件，共 {organize.human_size(size)}")
        self._sync_empty_hint()

    # ------------------------------------------------------------ 路径

    def pick_exe(self):
        """手动指定客户端主程序。"""
        cur = self.exe_var.get().strip()
        path = filedialog.askopenfilename(
            title="选择客户端主程序",
            initialdir=os.path.dirname(cur) if cur and os.path.isdir(
                os.path.dirname(cur)) else None,
            filetypes=[("程序", "*.exe"), ("全部文件", "*.*")])
        if path:
            self.exe_var.set(os.path.normpath(path))
            self._save()
            self._log(f"客户端位置已设为 {path}", "dim")

    def autofind_exe(self):
        """自动识别本机客户端主程序（注册表 / 卸载表 / 常见目录 / 运行中进程）。

        扫描要读注册表和几个目录，放到后台线程做，界面不卡；
        结果通过队列回到主线程再动控件。
        """
        self._log("正在自动识别客户端…", "dim")

        def work():
            try:
                from kgcore import player
                hit = player.scan()
            except Exception as e:                 # noqa: BLE001
                self._q.put(("exe", (None, str(e))))
                return
            if not hit:
                self._q.put(("exe", (None, "")))
                return
            self._q.put(("exe", (hit[0], hit[1] if len(hit) > 1 else "")))

        threading.Thread(target=work, daemon=True).start()

    def pick_out(self):
        d = filedialog.askdirectory(title="选择输出目录",
                                    initialdir=self.out_var.get() or HERE)
        if d:
            self.out_var.set(d)

    def _toggle_log(self):
        """「查看日志」：展开/收起右侧日志（展开后可用中间的分界线拖宽度）。"""
        if self.logwrap.winfo_ismapped():
            self.logwrap.grid_remove()
            self.divider.grid_remove()
            self.detail_btn.configure(text="查看日志")
        else:
            self.divider.grid()
            self.logwrap.configure(width=self._log_w)
            self.logwrap.grid()
            self.detail_btn.configure(text="收起日志")
            self.log.see("end")

    # ------------------------------------------------------------ 拖动分界线

    def _drag_press(self, ev):
        self._drag_x = ev.x_root
        self._drag_w0 = self.logwrap.winfo_width() or self._log_w
        return "break"

    def _drag_move(self, ev):
        """往左拖 ⇒ 日志变宽，往右拖 ⇒ 日志变窄；夹在上下限之间。"""
        if not self.logwrap.winfo_ismapped():
            return "break"
        w = self._drag_w0 + (self._drag_x - ev.x_root)
        w = max(LOG_W_MIN, min(LOG_W_MAX, int(w)))
        if w != self._log_w:
            self._log_w = w
            self.logwrap.configure(width=w)
        return "break"

    def _open_github(self, _e=None):
        try:
            webbrowser.open(GITHUB_URL)
        except Exception:
            pass

    def _open_afdian(self, _e=None):
        try:
            webbrowser.open(AFDIAN_URL)
        except Exception:
            pass

    def open_out(self):
        d = self.out_var.get().strip() or _default_out_dir()
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)          # noqa: S606 - 打开资源管理器
        except OSError as e:
            self._log(f"打不开输出目录：{e}", "err")

    # ------------------------------------------------------------ 日志

    def _log(self, text: str, tag: str = ""):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag or ())
        self.log.see("end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------ 转换

    def start(self):
        if self._worker and self._worker.is_alive():
            return
        if not self._files:
            messagebox.showinfo("还没有文件", "先添加要转换的文件或文件夹。")
            return
        out_root = self.out_var.get().strip() or _default_out_dir()
        if not os.path.isabs(out_root):
            out_root = os.path.join(HERE, out_root)
        try:
            os.makedirs(out_root, exist_ok=True)
        except OSError as e:
            messagebox.showerror("输出目录不可用", str(e))
            return
        if os.path.normcase(out_root) in {
                os.path.normcase(os.path.dirname(os.path.abspath(f.path)))
                for f in self._files} and not self.keep_var.get():
            if not messagebox.askyesno(
                    "确认",
                    "输出目录和源文件在同一处，且没有勾选「保留源文件」。\n"
                    "转换成功后会删除源文件，继续吗？"):
                return

        self._save()
        self._stop_flag = False
        self._done_items = 0
        self._done_bytes = 0
        self._done_secs = 0.0
        self._cur_idx = 0
        self._total = len(self._files)
        self._t0 = time.time()
        self._elapsed.clear()
        self._row_eta.clear()
        self.pbar.configure(value=0, maximum=max(1, self._total * 1000))
        self.eta_label.config(text="正在估算…")
        self._log("", "")
        for i in range(len(self._iids)):
            self._row_state(i, "等待", "wait", "—")
        self._log(f"开始转换 {self._total} 个文件，输出到 {out_root}", "acc")

        files = list(self._files)
        opts = dict(
            out_root=out_root,
            work_dir=HERE,
            by_singer=bool(self.singer_var.get()),
            by_album=bool(self.album_var.get()),
            rename=True,
            keep_original=bool(self.keep_var.get()),
            keep_cover=bool(self.cover_var.get()),
            player_exe=self.exe_var.get().strip(),
            verify=True,
        )
        if not self._spawn_worker(files, opts):
            # 子进程起不来（极少见）就退回线程：功能一样，只是界面会钝一点
            self._worker = threading.Thread(target=self._run, args=(files, opts),
                                            daemon=True)
            self._worker.start()

    def stop(self):
        if self._worker and self._worker.is_alive():
            self._stop_flag = True
            self._log("收到停止请求，正在收尾…", "warn")
            proc = self._proc
            if proc and proc.poll() is None:
                try:
                    proc.stdin.write("stop" + chr(10))
                    proc.stdin.flush()
                except Exception:               # noqa: BLE001
                    pass

    # -------------------------------------------------------- 子进程工作模式

    def _spawn_worker(self, files, opts) -> bool:
        """把这一批交给**另一个进程**去跑，成功返回 True。

        为什么不留在线程里：界面和转换都是纯 Python，同一个进程里只能抢
        GIL。拆成两个进程以后由操作系统分配核心，界面不再等解密让锁。
        """
        try:
            job = {"files": [f.path for f in files], "opts": dict(opts)}
            fd, job_path = tempfile.mkstemp(prefix="yinxia_job_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fo:
                json.dump(job, fo, ensure_ascii=False)
            if getattr(sys, "frozen", False):
                cmd = [sys.executable, "--worker", job_path]
            else:
                cmd = [sys.executable, "-X", "utf8", "-m", "kgcore.worker",
                       job_path]
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            proc = subprocess.Popen(
                cmd, cwd=HERE, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True, encoding="utf-8", bufsize=1)
        except Exception as e:                  # noqa: BLE001
            self._log(f"子进程模式启动失败，改用线程：{e}", "warn")
            return False

        self._proc = proc
        self._job_path = job_path
        self._worker = threading.Thread(target=self._read_worker, args=(proc,),
                                        daemon=True)
        self._worker.start()
        return True

    def _read_worker(self, proc):
        """读子进程吐出来的 JSON 行，翻译成和线程模式一样的事件。"""
        stats = {"ok": 0, "bad": 0}
        seen = False
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    self._q.put(("log", line))
                    continue
                seen = True
                kind = ev.get("t")
                if kind == "log":
                    self._q.put(("log", ev.get("msg", "")))
                elif kind == "start":
                    self._q.put(("item_start", int(ev.get("i", 0))))
                elif kind == "done":
                    self._q.put(("item_done", (int(ev.get("i", 0)),
                                               bool(ev.get("ok")),
                                               float(ev.get("elapsed", 0.0)),
                                               int(ev.get("size", 0)))))
                elif kind == "end":
                    stats = {"ok": int(ev.get("ok", 0)),
                             "bad": int(ev.get("bad", 0)),
                             "total_secs": time.time() - self._t0}
        except Exception as e:                  # noqa: BLE001
            self._q.put(("log", f"读取子进程输出失败：{e}"))
        try:
            proc.wait(timeout=5)
        except Exception:                       # noqa: BLE001
            pass
        if not seen and proc.returncode not in (0, None):
            # 一句都没吐出来就退了：把退出码报出来，别让用户对着空白发呆
            self._q.put(("log", f"    !! 转换进程异常退出（code {proc.returncode}）"))
        self._q.put(("done", stats))

    def _kill_proc(self):
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.stdin.write("stop" + chr(10))
            proc.stdin.flush()
        except Exception:                       # noqa: BLE001
            pass
        try:
            proc.wait(timeout=3)
        except Exception:                       # noqa: BLE001
            try:
                proc.kill()
            except Exception:                   # noqa: BLE001
                pass

    def _cleanup_job(self):
        path = getattr(self, "_job_path", "")
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
            self._job_path = ""

    # ------------------------------------------------------------ 线程模式

    def _run(self, files, opts):
        """工作线程：只跟队列打交道，不碰任何控件。"""
        stats = {"ok": 0, "bad": 0, "bytes": 0, "secs": 0.0}

        def log(msg: str):
            self._q.put(("log", msg))

        def should_stop() -> bool:
            return self._stop_flag

        def on_item_start(i, _f):
            self._q.put(("item_start", i))

        def on_item_done(i, _f, r):
            self._q.put(("item_done", (i, bool(r.ok), float(r.elapsed),
                                       int(r.size_out))))

        pipe = pipeline.Pipeline(log=log, should_stop=should_stop,
                                 on_item_start=on_item_start,
                                 on_item_done=on_item_done, **opts)
        try:
            rep = pipe.run(files)
        except Exception as e:                      # noqa: BLE001
            self._q.put(("log", f"出错：{e}"))
            self._q.put(("done", {"ok": 0, "bad": len(files),
                                  "bytes": 0, "secs": time.time() - self._t0,
                                  "error": str(e)}))
            return
        for r in rep.items:
            if r.ok:
                stats["ok"] += 1
                stats["bytes"] += r.size_out
                stats["secs"] += r.elapsed
            else:
                stats["bad"] += 1
        stats["total_secs"] = time.time() - self._t0
        self._q.put(("done", stats))

    # ------------------------------------------------------------ 队列泵

    def _pump(self):
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "log":
                    self._on_log_line(payload)
                elif kind == "item_start":
                    self._cur_idx = payload + 1
                    self._row_state(payload, "转换中", "cur", "…")
                    if 0 <= payload < len(self._iids):
                        self.tree.see(self._iids[payload])
                    self._update_progress()
                elif kind == "item_done":
                    self._on_item_done(payload)
                elif kind == "exe":
                    self._on_exe_found(payload)
                elif kind == "done":
                    self._on_done(payload)
        except queue.Empty:
            pass
        self.after(60, self._pump)

    def _on_exe_found(self, payload) -> None:
        """自动识别的结果回到主线程。"""
        path, source = payload
        if not path:
            if source:
                self._log(f"自动识别失败：{source}", "err")
            else:
                self._log("没找到客户端主程序，请点「选择」手动指定。", "err")
            return
        self.exe_var.set(os.path.normpath(str(path)))
        self._save()
        self._log(f"已找到客户端：{path}"
                  + (f"（{source}）" if source else ""), "ok")

    def _on_item_done(self, payload) -> None:
        """一个文件跑完：记耗时、标状态、重算总预计与每行预计。

        状态来自流水线的结构化回调，不再靠解析日志文本 —— 文本里凡是有
        「(」或重名文件都可能对错行，那是之前状态不更新的根因。
        """
        idx, ok, elapsed, _sout = payload
        if not (0 <= idx < len(self._files)):
            return
        self._done_items += 1
        self._done_bytes += int(self._files[idx].size)
        self._done_secs += elapsed
        self._elapsed[idx] = elapsed
        self._row_state(idx, "完成" if ok else "失败",
                        "ok" if ok else "err", _fmt_short(elapsed))
        self._update_progress()

    def _on_log_line(self, msg: str):
        tag = ""
        if msg.startswith("    ->"):
            tag = "ok"
        elif msg.startswith("    !!"):
            tag = "err"
        elif msg.startswith("    "):
            tag = "dim"
        elif msg.startswith("["):
            tag = "acc"
        self._log(msg, tag)

    def _update_progress(self):
        """进度条、**整批**剩余时间、以及每行的预计时间。

        速率只取「已完成文件的字节 / 它们自己的耗时」——不拿开始至今的墙钟
        去除总字节，那样速率会一路上涨、预计值一路缩水。
        """
        if not self._total:
            return
        self.pbar.configure(value=min(self.pbar["maximum"],
                                     self._done_items * 1000))

        speed = 0.0
        if self._done_items and self._done_secs > 0.004 and self._done_bytes:
            speed = (self._done_bytes / 1048576.0) / self._done_secs   # MB/s

        # 整批剩余：还没轮到的文件按实测速率外推（正在跑的那个算整份）
        left_mb = sum(f.size for i, f in enumerate(self._files)
                      if i >= self._done_items) / 1048576.0
        if self._done_items >= self._total:
            self.eta_label.config(text="即将完成")
        elif speed <= 0:
            self.eta_label.config(text="总预计 正在估算…")
        else:
            self.eta_label.config(text=f"总预计还需 {_fmt_dur(left_mb / speed)}")
        self._refresh_row_eta(speed)

    def _refresh_row_eta(self, speed: float) -> None:
        """把每行的「预计」刷新一遍：已完成的显示实测耗时，其余按速率估算。"""
        for i, f in enumerate(self._files):
            if i >= len(self._iids):
                break
            if i in self._elapsed:
                txt = _fmt_short(self._elapsed[i])
            elif speed > 0:
                txt = _fmt_short((f.size / 1048576.0) / speed)
            else:
                txt = "—"
            if self._row_eta.get(i) != txt:
                iid = self._iids[i]
                try:
                    cur = list(self.tree.item(iid, "values"))
                    if len(cur) < 7:
                        continue
                    cur[3] = txt
                    self.tree.item(iid, values=tuple(cur))
                    self._row_eta[i] = txt
                except tk.TclError:
                    pass

    def _on_done(self, stats):
        self._cleanup_job()
        ok = stats.get("ok", 0)
        bad = stats.get("bad", 0)
        secs = stats.get("total_secs") or (time.time() - self._t0)
        self.pbar.configure(value=self.pbar["maximum"])
        self.eta_label.config(text=f"总用时 {_fmt_dur(secs)}")
        self._log("", "")
        if bad:
            self._log(f"完成 {ok} 个，失败 {bad} 个，用时 {secs:.1f} 秒。", "warn")
        else:
            self._log(f"完成 {ok} 个，用时 {secs:.1f} 秒。", "ok")
        if stats.get("bytes"):
            self._log(f"输出体积合计 {organize.human_size(stats['bytes'])}。", "dim")
        if self._stop_flag:
            self._log("已按要求停止，剩下的文件没有处理。", "warn")
            for i, iid in enumerate(self._iids):
                if self.tree.set(iid, "state") in ("等待", "转换中"):
                    self._row_state(i, "未处理", "skip")
            self._stop_flag = False
        self._worker = None
        self._proc = None


def _fmt_dur(sec: float) -> str:
    sec = max(0, int(round(sec)))
    if sec < 60:
        return f"约 {sec} 秒"
    if sec < 3600:
        return f"约 {sec // 60} 分 {sec % 60} 秒"
    return f"约 {sec // 3600} 小时 {sec % 3600 // 60} 分"


def _fmt_short(sec: float) -> str:
    """列表里用的紧凑写法：0.9s / 12s / 1m12s。"""
    sec = max(0.0, float(sec))
    if sec < 10:
        return f"{sec:.1f}s"
    sec = int(round(sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec // 3600}h{sec % 3600 // 60:02d}m"


def _dpi_aware():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _asset_dir() -> str:
    """图标等静态资源所在目录（源码运行与打包后都成立）。

    打包后 datas 落在解包目录（onedir 时是 <exe 同级>/_internal），
    不是 exe 自己的目录，所以优先用 sys._MEIPASS。
    """
    base = getattr(sys, "_MEIPASS", None) or _app_dir()
    return os.path.join(base, "assets")


def _app_dir() -> str:
    """程序所在目录：源码运行取脚本目录，冻结后取 exe 目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return HERE


def _redirect_cli_output() -> str:
    """冻结版没有控制台，把命令行输出落到日志文件，返回日志路径。"""
    import datetime

    base = os.path.join(_app_dir(), "yinxia_data", "logs")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        return ""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(base, f"cli_{stamp}.log")
    try:
        f = open(path, "w", encoding="utf-8", buffering=1)
    except OSError:
        return ""
    sys.stdout = f
    sys.stderr = f
    return path


def main() -> int:
    argv = sys.argv[1:]

    # 界面把转换交给子进程时，子进程就是从这儿进来的
    if argv and argv[0] == "--worker":
        from kgcore import worker
        return worker.main(argv[1:])

    # 冻结版只有一个 exe：带 --cli 就走命令行，否则开界面
    if argv and argv[0] == "--cli":
        rest = argv[1:]
        log_path = _redirect_cli_output() if getattr(sys, "frozen", False) else ""
        import yinxia
        if not rest or rest[0] in ("-h", "--help"):
            yinxia.main(["--help"])
            rc = 0 if rest else 2
        else:
            rc = yinxia.main(rest)
        if log_path:
            print(f"\n[日志] {log_path}", flush=True)
        return rc

    # 默认 5 ms 才轮到别的线程一次，界面在解密时就会顿；调到 2 ms 让 Tk 更容易插进来
    sys.setswitchinterval(0.002)

    _dpi_aware()
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())