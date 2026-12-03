# -*- coding: utf-8 -*-
"""文件名清洗与日志脱敏。

两件事：
  * 把曲名 / 歌手名清成能当文件名的字符串（各平台都可能往标签里塞非法字符）；
  * 打印任何路径之前先把本机用户目录抹掉 —— 日志会被用户贴到 issue 里，
    没必要带上他的账户名。

本模块不解析、不缓存、不打印任何账号信息：整个程序只读密钥库里的
`ShareFileItems`（歌名 / 歌手 / 密钥），其余表在解密产物落盘前就被删掉了。
"""

from __future__ import annotations

import re
from pathlib import Path

_HOME = str(Path.home())

_RE_WIN_USER = re.compile(r"(?i)(\\Users\\)[^\\/\s]+")
_RE_NIX_USER = re.compile(r"(?i)(/home/)([^/\s]+)")
_RE_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def scrub(text: str) -> str:
    """抹掉文本里的本机用户目录与联系方式。所有日志输出都经过这里。"""
    if not text:
        return text
    out = str(text)
    if _HOME and _HOME in out:
        out = out.replace(_HOME, "~").replace(_HOME.replace("\\", "/"), "~")
    out = _RE_WIN_USER.sub(r"\1<user>", out)
    out = _RE_NIX_USER.sub(r"\1<user>", out)
    out = _RE_PHONE.sub("<phone>", out)
    out = _RE_EMAIL.sub("<email>", out)
    return out


def safe_name(name: str, fallback: str = "track") -> str:
    """把曲名 / 专辑名清成安全的文件名。"""
    if not name:
        return fallback
    s = scrub(name)
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > 120:
        s = s[:120]
    return s or fallback


def strip_quality_suffix(stem: str) -> str:
    """去掉下载器附加的音质后缀（`_H` / `_SQ` / `_FLAC` 之类），可叠加。

    只动尾部标记，不动歌名中间的下划线。
    """
    s = stem
    while True:
        new = re.sub(r"_(H|EM|SQ|HQ|LQ|SD|FQ|MM|DTS|FLAC\d?|KGMA?|KGG)$",
                     "", s, flags=re.I)
        if new == s:
            break
        s = new
    return s.strip(" _-.")


def redact_key(data: bytes | str, show: int = 4) -> str:
    """密钥脱敏：只露前几位，长度照实给出便于排查。"""
    if isinstance(data, bytes):
        s = data.hex()
    else:
        s = str(data or "")
    if not s:
        return "(empty)"
    return f"{s[:show]}…({len(s)} chars)"