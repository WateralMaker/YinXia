# -*- coding: utf-8 -*-
"""音匣 kgcore —— 加密音频转换引擎（仅覆盖 .kgm / .kgma / .vpr / .kgg）。

面向「把自己的加密音频转成通用格式」这一件事，纯标准库实现，无第三方依赖。

模块分工：
    kgm.py        .kgm / .kgma / .vpr —— 密钥在文件头，完全离线
    kgg.py        .kgg —— 密钥在客户端密钥库里（并负责解那个库）
    aes.py        AES-128 加解密（纯 Python，可用时自动走优化库）
    cover.py      封面读写（内嵌 + 另存同名图片）
    meta.py       容器标签读取（FLAC / Ogg / MP3 / M4A）
    organize.py   扫描、归档目录与文件名规则
    pipeline.py   批量流水线
    player.py     客户端定位与启停（只在取缺失密钥时用到）
    names.py      文件名清洗与日志脱敏
"""

__all__ = [
    "aes", "cover", "kgg", "kgm", "meta", "names", "organize",
    "pipeline", "player",
]

__version__ = "1.0"
__author__ = "WateralMaker"