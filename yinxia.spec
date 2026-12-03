# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包规格 —— 音匣 V1.0（音频格式转换）

用法（在项目根目录）：
    <python> -m PyInstaller --clean --noconfirm yinxia.spec

产物：
    dist/音匣/音匣.exe      ← 单目录版，启动快，直接分发

★ 关键点：
  1. tkinterdnd2 带 tkdnd 原生库（Dll + Tcl 脚本混合），必须整个目录收进来，
     否则冻结环境里拖拽找不到库、静默失效。
  2. 不做 --onefile：tkdnd 解压到临时目录后 Tcl 的 auto_path 容易算错。
  3. 不打包任何用户数据；运行数据由程序自己写到 exe 同级的 yinxia_data。
  4. GUI 程序用 console=False；命令行模式靠 --cli 参数，日志写文件。
  5. exe 名用中文「音匣」，内部标识一律 ASCII「yinxia」。
  6. 图标在 assets/ 里：yinxia.ico 给 exe，yinxia_*.png 给窗口与顶栏。
"""

import os

from PyInstaller.utils.hooks import collect_all

HERE = os.path.abspath(os.getcwd())

dnd_datas, dnd_binaries, dnd_hiddenimports = collect_all("tkinterdnd2")

datas = list(dnd_datas)
# 图标资源（exe 用 .ico，界面用 .png）
_assets = os.path.join(HERE, "assets")
if os.path.isdir(_assets):
    datas.append((_assets, "assets"))
binaries = list(dnd_binaries)
hiddenimports = list(dnd_hiddenimports)

# 保险：显式把 tkdnd 目录整个带上（collect_all 在部分版本下会漏 tcl 脚本）
try:
    import tkinterdnd2

    tkdnd_root = os.path.join(os.path.dirname(tkinterdnd2.__file__), "tkdnd")
    if os.path.isdir(tkdnd_root):
        for root, _dirs, files in os.walk(tkdnd_root):
            for fn in files:
                src = os.path.join(root, fn)
                rel = os.path.relpath(root, os.path.dirname(tkinterdnd2.__file__))
                datas.append((src, rel))
except Exception:
    pass

# 本项目模块（纯 .py，PyInstaller 会自动分析，显式列出更保险）
hiddenimports += [
    "kgcore",
    "kgcore.aes",
    "kgcore.cover",
    "kgcore.kgg",
    "kgcore.kgm",
    "kgcore.sched",
    "kgcore.worker",
    "kgcore.meta",
    "kgcore.names",
    "kgcore.organize",
    "kgcore.pipeline",
    "kgcore.player",
]

a = Analysis(
    ["yinxia_gui.py"],
    pathex=[HERE],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "numpy",
        "PIL",
        "matplotlib",
        "scipy",
        "pandas",
        "pytest",
        "setuptools",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="音匣",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(HERE, "assets", "yinxia.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="音匣",
)