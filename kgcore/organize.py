"""归档 —— 按歌手/专辑分文件夹、决定文件名顺序，并清掉下载后缀。

用户拍板：批量扫描 + 转换 + 按歌手/专辑归档 + 去掉 _H/_EM 等后缀。
全部本地操作，不联网。
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .names import safe_name, strip_quality_suffix

# 扫描时跳过的目录（避免扫进系统/缓存）
SKIP_DIRS = {
    "$RECYCLE.BIN", "System Volume Information", "node_modules",
    ".git", "AppData", "Windows", "$WinREAgent", "Config.Msi",
}

# 扫描时认的加密后缀：
#   .kgm / .kgma / .vpr   密钥在文件头里，完全离线
#   .kgg                  密钥在客户端密钥库里
SCAN_EXTS = {".kgm", ".kgma", ".kgg", ".vpr"}

# ---------------------------------------------------------------- 文件名顺序
# 文件名顺序：默认「歌手 - 歌名」，可选「歌名 - 歌手」。
NAME_ORDER_ARTIST = "artist-title"   # 歌手 - 歌名（旧行为，默认）
NAME_ORDER_TITLE = "title-artist"    # 歌名 - 歌手
NAME_ORDERS = (NAME_ORDER_ARTIST, NAME_ORDER_TITLE)
NAME_ORDER_SEP = " - "


def normalize_name_order(value: str | None) -> str:
    """把界面/CLI 传进来的写法归一到上面两个常量之一，认不出就当默认。

    ★ 空格也一并去掉 —— 因为 `name_order_desc()` 输出的「歌名 - 歌手」带空格，
      而界面上的下拉框直接拿它当选项文本。不归一下的话，界面选「歌名 - 歌手」
      会被判成认不出而静默退回默认，用户会以为开关没生效。
    """
    v = (value or "").strip().lower().replace("_", "-").replace(" ", "")
    if v in ("title-artist", "title", "song-artist", "歌名-歌手", "歌名在前"):
        return NAME_ORDER_TITLE
    return NAME_ORDER_ARTIST


def name_order_desc(order: str) -> str:
    """给界面/日志用的一句话描述，免得各处各写一套文案。"""
    return ("歌名 - 歌手" if normalize_name_order(order) == NAME_ORDER_TITLE
            else "歌手 - 歌名")


@dataclass
class Found:
    path: str
    size: int


def scan(paths: list[str], recursive: bool = True, max_files: int = 20000) -> list[Found]:
    """扫描输入路径（文件或目录），返回待处理文件。"""
    out: list[Found] = []
    seen: set[str] = set()

    def add(p: str):
        rp = os.path.abspath(p)
        if rp in seen:
            return
        seen.add(rp)
        try:
            sz = os.path.getsize(rp)
        except OSError:
            return
        out.append(Found(path=rp, size=sz))

    for raw in paths:
        p = Path(raw)
        if p.is_file():
            if p.suffix.lower() in SCAN_EXTS:
                add(str(p))
            continue
        if not p.is_dir():
            continue
        if recursive:
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith("$")]
                for f in files:
                    if Path(f).suffix.lower() in SCAN_EXTS:
                        add(os.path.join(root, f))
                        if len(out) >= max_files:
                            return out
        else:
            for f in p.iterdir():
                if f.is_file() and f.suffix.lower() in SCAN_EXTS:
                    add(str(f))
                    if len(out) >= max_files:
                        return out
    return out


def target_path(
    out_root: str,
    src_path: str,
    ext: str,
    artist: str = "",
    album: str = "",
    title: str = "",
    by_singer: bool = True,
    by_album: bool = True,
    rename: bool = True,
    name_order: str = NAME_ORDER_ARTIST,
    use_folders: bool | None = None,
    dedup_counter: int = 0,
) -> str:
    """算输出路径。

    ★ 分层由**两个独立开关**控制（用户 2026-10-15 要求把原来那个
      「按 歌手/专辑 分文件夹」拆成两个）：

        by_singer   by_album   结果
        ---------   --------   ------------------------------------------
          1           1        <out>/<歌手>/<专辑>/<名>.<ext>   ← 原行为
          1           0        <out>/<歌手>/<名>.<ext>
          0           1        <out>/<专辑>/<名>.<ext>
          0           0        <out>/<名>.<ext>                ← 原「关掉」

    ★ 文件名顺序由 name_order 控制：
        artist-title  歌手 - 歌名   ← 旧行为，默认
        title-artist  歌名 - 歌手

    use_folders 是旧参数（一刀切两个开关），只为兼容老调用方保留；
    传了它就覆盖上面两个。
    """
    if use_folders is not None:
        by_singer = by_album = bool(use_folders)

    order = normalize_name_order(name_order)

    if rename:
        stem = title or strip_quality_suffix(Path(src_path).stem)
        stem = safe_name(stem, fallback="track")
    else:
        stem = safe_name(Path(src_path).stem, fallback="track")

    if title and artist and rename:
        a = safe_name(artist)
        name = (f"{stem}{NAME_ORDER_SEP}{a}" if order == NAME_ORDER_TITLE
                else f"{a}{NAME_ORDER_SEP}{stem}")
    else:
        name = stem

    if dedup_counter:
        name = f"{name} ({dedup_counter})"

    parts: list[str] = [out_root]
    if by_singer and artist:
        parts.append(safe_name(artist, "Unknown Artist"))
    if by_album:
        a = album or "Unknown Album"
        parts.append(safe_name(a, "Unknown Album"))
    parts.append(name + ext)
    return os.path.join(*parts)


def ensure_dir_for(path: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)


def unique_path(path: str) -> str:
    """目标已存在时找不冲突的名字。"""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    for i in range(1, 1000):
        p = f"{root} ({i}){ext}"
        if not os.path.exists(p):
            return p
    return path


def move_original(src: str, archive_dir: str) -> str:
    """把原加密文件移到归档目录（可选功能，默认不启用）。"""
    os.makedirs(archive_dir, exist_ok=True)
    dst = unique_path(os.path.join(archive_dir, os.path.basename(src)))
    shutil.move(src, dst)
    return dst


def human_size(n: float) -> str:
    """字节数转成人看的写法（1024 进制，保留两位）。"""
    n = float(max(0, int(n or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} TB"


def folder_mode_desc(by_singer: bool, by_album: bool) -> str:
    """给界面/日志用的一句话描述，避免多处各写一套文案。"""
    if by_singer and by_album:
        return "歌手/专辑"
    if by_singer:
        return "歌手"
    if by_album:
        return "专辑"
    return "不建子文件夹"
