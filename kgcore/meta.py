"""元数据读取：解密后的 FLAC / OGG 里取标题、艺术家、专辑、时长。

不依赖第三方库（mutagen 没装），自己按规范解析。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional


@dataclass
class TrackMeta:
    title: str = ""
    artist: str = ""
    album: str = ""
    track_no: str = ""
    duration: float = 0.0
    sample_rate: int = 0
    channels: int = 0
    bits: int = 0
    source: str = ""


# ---------------- FLAC ----------------

_FLAC_VC_KEYS = {
    "TITLE": "title",
    "ARTIST": "artist",
    "ALBUM": "album",
    "TRACKNUMBER": "track_no",
}


def _read_flac_meta(path: str, max_meta: int = 4 << 20) -> tuple[TrackMeta, int]:
    m = TrackMeta(source="flac")
    with open(path, "rb") as f:
        if f.read(4) != b"fLaC":
            return m, 0
        read_total = 4
        first_audio = 0
        while read_total < max_meta:
            hdr = f.read(4)
            if len(hdr) < 4:
                break
            read_total += 4
            is_last = bool(hdr[0] & 0x80)
            btype = hdr[0] & 0x7F
            blen = int.from_bytes(hdr[1:4], "big")
            block = f.read(blen)
            read_total += blen

            if btype == 0:  # STREAMINFO
                # 布局（block 从 offset 0 起，不含 4 字节块头）：
                #   +0 min blocksize(16) +2 max blocksize(16)
                #   +4 min framesize(24) +7 max framesize(24)
                #   +10 起 64 bit: sample_rate(20) | channels-1(3) | bps-1(5) | total_samples(36)
                if len(block) >= 34:
                    packed = int.from_bytes(block[10:18], "big")
                    sr = (packed >> 44) & 0xFFFFF
                    ch = ((packed >> 41) & 0x7) + 1
                    bps = ((packed >> 36) & 0x1F) + 1
                    total = packed & 0xFFFFFFFFF
                    m.sample_rate = sr
                    m.channels = ch
                    m.bits = bps
                    if sr:
                        m.duration = total / float(sr)

            elif btype == 4:  # VORBIS_COMMENT
                off = 0
                if len(block) < 8:
                    pass
                else:
                    vlen = struct.unpack_from("<I", block, 0)[0]
                    off = 4 + vlen
                    if off + 4 <= len(block):
                        n = struct.unpack_from("<I", block, off)[0]
                        off += 4
                        for _ in range(n):
                            if off + 4 > len(block):
                                break
                            l = struct.unpack_from("<I", block, off)[0]
                            off += 4
                            item = block[off : off + l]
                            off += l
                            try:
                                s = item.decode("utf-8", "replace")
                            except Exception:
                                continue
                            if "=" in s:
                                k, v = s.split("=", 1)
                                attr = _FLAC_VC_KEYS.get(k.upper())
                                if attr and not getattr(m, attr):
                                    setattr(m, attr, v.strip())

            if is_last:
                first_audio = read_total
                break
    return m, first_audio


# ---------------- OGG / Vorbis ----------------

def _ogg_packets(path: str, max_bytes: int = 1 << 20):
    """顺序读 OGG 页，产出完整包（只读到 max_bytes）。"""
    buf = b""
    with open(path, "rb") as f:
        read = 0
        while read < max_bytes:
            hdr = f.read(27)
            if len(hdr) < 27 or hdr[0:4] != b"OggS":
                break
            read += 27
            nseg = hdr[26]
            seg = f.read(nseg)
            read += nseg
            if len(seg) < nseg:
                break
            plen = sum(seg)
            body = f.read(plen)
            read += plen
            if len(body) < plen:
                break
            buf += body
            if seg and seg[-1] >= 255:
                continue
            yield buf
            buf = b""


def _read_ogg_meta(path: str) -> TrackMeta:
    m = TrackMeta(source="ogg")
    pkts = list(_ogg_packets(path))
    for i, p in enumerate(pkts):
        if p.startswith(b"\x01vorbis") and len(p) >= 30:
            ch = p[11]
            sr = struct.unpack_from("<I", p, 12)[0]
            m.channels = ch
            m.sample_rate = sr
        elif p.startswith(b"\x03vorbis"):
            off = 7
            vlen = struct.unpack_from("<I", p, off)[0]
            off += 4
            off += vlen
            n = struct.unpack_from("<I", p, off)[0]
            off += 4
            for _ in range(n):
                if off + 4 > len(p):
                    break
                l = struct.unpack_from("<I", p, off)[0]
                off += 4
                item = p[off : off + l]
                off += l
                try:
                    s = item.decode("utf-8", "replace")
                except Exception:
                    continue
                if "=" in s:
                    k, v = s.split("=", 1)
                    attr = _FLAC_VC_KEYS.get(k.upper())
                    if attr and not getattr(m, attr):
                        setattr(m, attr, v.strip())
    return m


# ---------------- 对外 ----------------

def read_meta(path: str) -> TrackMeta:
    """自动识别 FLAC / OGG 并读元数据。失败返回空 TrackMeta。"""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
    except OSError:
        return TrackMeta()

    try:
        if head == b"fLaC":
            m, _ = _read_flac_meta(path)
            return m
        if head == b"OggS":
            return _read_ogg_meta(path)
    except Exception:
        pass
    return TrackMeta()
