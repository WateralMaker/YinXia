"""封面 —— 从音频容器里读取、写回专辑封面。

两种处置互不冲突，能都做就都做：

  * **内嵌**：把图片写进容器自己的元数据块（FLAC 的 PICTURE、MP3 的 APIC），
    导入任何播放器都能看到图。Ogg 要重分页、M4A 要改 stco 偏移，都会动到音频
    数据，所以这两类只做另存。
  * **另存**：在音频旁边放一张同名图片。这是通用兜底。

解密只还原音频流，容器里的图片块不会自己跟过来；本模块负责把它补回去。
任何一步失败都不算错误 —— 音频已经导出成功，封面丢了只是可惜，不该判失败。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


# ------------------------------------------------------------------ 图片本体

def image_mime(data: bytes) -> str:
    """靠魔数认图片类型。认不出按 JPEG 处理（封面绝大多数是 JPEG）。"""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


_MIME_EXT = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg",
    "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/bmp": ".bmp",
}


def image_ext(mime: str) -> str:
    return _MIME_EXT.get((mime or "").lower().strip(), ".jpg")


def image_size(data: bytes) -> tuple[int, int]:
    """从图片头读宽高（只为写进 FLAC 结构，读不出就填 0，不影响可用性）。"""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            w = int.from_bytes(data[16:20], "big")
            h = int.from_bytes(data[20:24], "big")
            return w, h
        if data[:3] == b"\xff\xd8\xff":
            i = 2
            n = len(data)
            while i + 9 < n:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seglen = int.from_bytes(data[i + 2 : i + 4], "big")
                # SOF0..SOF15（跳过 DHT=D4 / JPG=C4 / DAC=CC）
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h = int.from_bytes(data[i + 5 : i + 7], "big")
                    w = int.from_bytes(data[i + 7 : i + 9], "big")
                    return w, h
                i += 2 + seglen
    except Exception:
        pass
    return 0, 0


@dataclass
class Cover:
    data: bytes
    mime: str = ""
    width: int = 0
    height: int = 0

    def __post_init__(self):
        if not self.mime:
            self.mime = image_mime(self.data)
        if not self.width or not self.height:
            w, h = image_size(self.data)
            self.width = self.width or w
            self.height = self.height or h

    @property
    def ext(self) -> str:
        return image_ext(self.mime)

    def __bool__(self) -> bool:
        return bool(self.data)


# ------------------------------------------------------------------ FLAC 结构

def build_picture_block(c: Cover, desc: str = "", ptype: int = 3) -> bytes:
    """构造 FLAC PICTURE(6) 块的内容（不含 4 字节块头）。

    格式：类型(4) MIME长度(4)+MIME 描述长度(4)+描述 宽(4) 高(4) 色深(4) 色数(4)
          数据长度(4)+数据
    """
    out = bytearray()
    out += int(ptype).to_bytes(4, "big")
    mb = (c.mime or "image/jpeg").encode("ascii", "replace")
    out += len(mb).to_bytes(4, "big") + mb
    db = desc.encode("utf-8")
    out += len(db).to_bytes(4, "big") + db
    out += int(c.width).to_bytes(4, "big")
    out += int(c.height).to_bytes(4, "big")
    out += (24).to_bytes(4, "big")      # 色深
    out += (0).to_bytes(4, "big")       # 索引色数（非索引图填 0）
    out += len(c.data).to_bytes(4, "big") + c.data
    return bytes(out)


def parse_picture_block(b: bytes) -> Optional[Cover]:
    """解析 FLAC PICTURE 块内容 -> Cover。"""
    if len(b) < 32:
        return None
    try:
        off = 4                                     # 图片类型
        ml = int.from_bytes(b[off : off + 4], "big")
        off += 4
        mime = b[off : off + ml].decode("ascii", "replace")
        off += ml
        dl = int.from_bytes(b[off : off + 4], "big")
        off += 4 + dl                               # 跳过描述
        w = int.from_bytes(b[off : off + 4], "big")
        off += 4
        h = int.from_bytes(b[off : off + 4], "big")
        off += 4 + 4 + 4                            # 跳色深、色数
        pl = int.from_bytes(b[off : off + 4], "big")
        off += 4
        data = b[off : off + pl]
        if len(data) < pl:
            return None
        return Cover(data=data, mime=mime, width=w, height=h)
    except Exception:
        return None


# ------------------------------------------------------------------ 各部读取

def _read_flac_cover(path: str, max_meta: int = 16 << 20) -> Optional[Cover]:
    with open(path, "rb") as f:
        if f.read(4) != b"fLaC":
            return None
        read = 4
        while read < max_meta:
            hdr = f.read(4)
            if len(hdr) < 4:
                return None
            read += 4
            last = bool(hdr[0] & 0x80)
            btype = hdr[0] & 0x7F
            blen = int.from_bytes(hdr[1:4], "big")
            if btype == 6:
                return parse_picture_block(f.read(blen))
            f.seek(blen, 1)
            read += blen
            if last:
                return None
    return None


def _ogg_packets(path: str, max_bytes: int = 4 << 20):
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


def _read_ogg_cover(path: str) -> Optional[Cover]:
    """Vorbis comment 里的 METADATA_BLOCK_PICTURE（base64 的 FLAC PICTURE）。"""
    import base64

    for p in _ogg_packets(path):
        if not p.startswith(b"\x03vorbis"):
            continue
        off = 7
        vlen = int.from_bytes(p[off : off + 4], "little")
        off += 4 + vlen
        n = int.from_bytes(p[off : off + 4], "little")
        off += 4
        for _ in range(n):
            if off + 4 > len(p):
                break
            l = int.from_bytes(p[off : off + 4], "little")
            off += 4
            item = p[off : off + l]
            off += l
            if item[:24].upper() == b"METADATA_BLOCK_PICTURE=":
                try:
                    raw = base64.b64decode(item[23:])
                except Exception:
                    continue
                c = parse_picture_block(raw)
                if c:
                    return c
        break
    return None


def _synchsafe(b: bytes) -> int:
    return (b[0] << 21) | (b[1] << 14) | (b[2] << 7) | b[3]


def _strip_apic(body: bytes, ver: int) -> bytes:
    """把 ID3v2 里的 APIC 帧剔掉，其余帧与尾部 padding 原样保留。

    ★ 必须先剔再加：不然源文件本来就有封面时，重复转换会一首歌挂两张图，
      体积白涨一倍（实测 6.26MB -> 8.01MB）。
    """
    out = bytearray()
    off = 0
    n = len(body)
    while off + 10 <= n:
        fid = body[off : off + 4]
        if not fid.strip(b"\x00"):
            break                                   # 进 padding 区了，后面原样搬运
        fsz = _synchsafe(body[off + 4 : off + 8]) if ver >= 4 else int.from_bytes(
            body[off + 4 : off + 8], "big")
        if fsz <= 0 or off + 10 + fsz > n:
            break
        if fid != b"APIC":
            out += body[off : off + 10 + fsz]
        off += 10 + fsz
    out += body[off:]
    return bytes(out)


def _read_mp3_cover(path: str) -> Optional[Cover]:
    with open(path, "rb") as f:
        head = f.read(10)
        if head[:3] != b"ID3" or len(head) < 10:
            return None
        ver = head[3]
        size = _synchsafe(head[6:10])
        blob = f.read(size)
    off = 0
    while off + 10 <= len(blob):
        fid = blob[off : off + 4]
        if not fid.strip(b"\x00"):
            break
        fsz = _synchsafe(blob[off + 4 : off + 8]) if ver >= 4 else int.from_bytes(
            blob[off + 4 : off + 8], "big")
        if fsz <= 0 or off + 10 + fsz > len(blob):
            break
        if fid == b"APIC":
            body = blob[off + 10 : off + 10 + fsz]
            try:
                enc = body[0]
                p = 1
                mime_end = body.index(b"\x00", p)
                mime = body[p:mime_end].decode("ascii", "replace")
                p = mime_end + 1 + 1                    # 跳过 MIME + 图片类型
                if enc in (1, 2):                       # UTF-16 描述，双字节 0 结尾
                    while p + 1 < len(body) and not (body[p] == 0 and body[p + 1] == 0):
                        p += 2
                    p += 2
                else:
                    p = body.index(b"\x00", p) + 1
                return Cover(data=body[p:], mime=mime)
            except Exception:
                return None
        off += 10 + fsz
    return None


def _read_mp4_cover(path: str) -> Optional[Cover]:
    """在文件前 4MB 里找 moov/udta/meta/ilst/covr（大多数编码器 moov 在前）。"""
    try:
        with open(path, "rb") as f:
            blob = f.read(4 << 20)
    except OSError:
        return None

    def walk(start: int, end: int, want: bytes, depth: int = 0):
        off = start
        while off + 8 <= end:
            size = int.from_bytes(blob[off : off + 4], "big")
            typ = blob[off + 4 : off + 8]
            hdr = 8
            if size == 1:
                if off + 16 > end:
                    return None
                size = int.from_bytes(blob[off + 8 : off + 16], "big")
                hdr = 16
            elif size == 0:
                size = end - off
            if size < hdr or off + size > end:
                return None
            if typ == want:
                return blob[off + hdr : off + size]
            if typ in (b"moov", b"udta", b"meta", b"ilst") and depth < 6:
                inner = off + hdr + (4 if typ == b"meta" else 0)
                r = walk(inner, off + size, want, depth + 1)
                if r:
                    return r
            off += size
        return None

    covr = walk(0, len(blob), b"covr")
    if not covr:
        return None
    # covr 里是一个 data 子 atom：size(4) 'data'(4) flags(4) reserved(4) payload
    if len(covr) < 16 or covr[4:8] != b"data":
        return None
    flags = int.from_bytes(covr[8:12], "big") & 0xFFFFFF
    payload = covr[16:]
    mime = {13: "image/jpeg", 14: "image/png", 27: "image/bmp"}.get(flags, "")
    return Cover(data=payload, mime=mime)


# ------------------------------------------------------------------ 对外：读

def extract_cover(path: str) -> Optional[Cover]:
    """从任意支持的音频文件里取出封面。没有就返回 None。"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return None
    try:
        if head[:4] == b"fLaC":
            return _read_flac_cover(path)
        if head[:4] == b"OggS":
            return _read_ogg_cover(path)
        if head[:3] == b"ID3":
            return _read_mp3_cover(path)
        if head[4:8] == b"ftyp":
            return _read_mp4_cover(path)
    except Exception:
        pass
    return None


# ------------------------------------------------------------------ 对外：写

def _embed_flac(path: str, c: Cover) -> bool:
    """把封面写进 FLAC：移除旧 PICTURE/PADDING，追加新 PICTURE，音频帧原样搬运。"""
    import shutil

    blocks: list[tuple[int, bytes]] = []
    with open(path, "rb") as f:
        if f.read(4) != b"fLaC":
            return False
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                return False
            last = bool(hdr[0] & 0x80)
            btype = hdr[0] & 0x7F
            blen = int.from_bytes(hdr[1:4], "big")
            data = f.read(blen)
            if len(data) < blen:
                return False
            if btype in (1, 6):          # 丢掉旧 PADDING 与旧 PICTURE
                if last:
                    break
                continue
            blocks.append((btype, data))
            if last:
                break
        audio_off = f.tell()

    if not blocks or blocks[0][0] != 0:
        return False                     # STREAMINFO 必须是第一个块

    tmp = path + ".covtmp"
    try:
        # ★ 读句柄必须先关掉再 os.replace：Windows 不许替换一个还开着句柄的文件
        #   （否则 [WinError 32] 另一个程序正在使用此文件）。所以这里重新开一次读。
        with open(path, "rb") as f, open(tmp, "wb") as o:
            pic = build_picture_block(c, desc="Cover (front)")
            allb = blocks + [(6, pic)]
            o.write(b"fLaC")
            for i, (bt, bd) in enumerate(allb):
                lastflag = 0x80 if i == len(allb) - 1 else 0
                o.write(bytes([lastflag | bt]))
                o.write(len(bd).to_bytes(3, "big"))
                o.write(bd)
            f.seek(audio_off)
            shutil.copyfileobj(f, o, length=1 << 20)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def _embed_mp3(path: str, c: Cover) -> bool:
    """把 APIC 帧插到 ID3v2 最前面。只改标签区大小，音频数据整体后移。"""
    import shutil

    with open(path, "rb") as f:
        head = f.read(10)
        if head[:3] != b"ID3" or len(head) < 10:
            return False
        ver = head[3]
        flags = head[5]
        old_size = _synchsafe(head[6:10])
        old_body = f.read(old_size)
        if len(old_body) < old_size:
            return False
    audio_off = 10 + old_size + (10 if flags & 0x10 else 0)   # 有 footer 就得跳过
    old_body = _strip_apic(old_body, ver)

    desc = b""
    frame_body = (
        b"\x00"                            # 编码：ISO-8859-1
        + (c.mime or "image/jpeg").encode("ascii", "replace") + b"\x00"
        + b"\x03"                          # 图片类型：封面（正面）
        + desc + b"\x00"
        + c.data
    )
    if ver >= 4:
        fs = len(frame_body)
        szb = bytes([(fs >> 21) & 0x7F, (fs >> 14) & 0x7F,
                     (fs >> 7) & 0x7F, fs & 0x7F])
    else:
        szb = len(frame_body).to_bytes(4, "big")
    frame = b"APIC" + szb + b"\x00\x00" + frame_body

    new_body = frame + old_body
    n = len(new_body)
    new_size = bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F,
                      (n >> 7) & 0x7F, n & 0x7F])

    tmp = path + ".covtmp"
    try:
        # ★ 同 _embed_flac：读句柄先关掉，_synchsafe 头本身不改音频字节，只把音频整体后移
        with open(path, "rb") as f, open(tmp, "wb") as o:
            o.write(b"ID3" + bytes([ver, head[4], flags & ~0x10]) + new_size)
            o.write(new_body)
            f.seek(audio_off)
            shutil.copyfileobj(f, o, length=1 << 20)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def embed_cover(path: str, c: Cover) -> bool:
    """把封面内嵌进音频文件。支持 FLAC / MP3；OGG、M4A 返回 False（见模块开头说明）。"""
    if not c or not c.data:
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    try:
        if head[:4] == b"fLaC":
            return _embed_flac(path, c)
        if head[:3] == b"ID3":
            return _embed_mp3(path, c)
    except Exception:
        pass
    return False


def export_cover(audio_path: str, c: Cover) -> str:
    """把封面另存为与音频同名的图片（播放器会自动配对）。失败返回空串。"""
    if not c or not c.data:
        return ""
    stem = os.path.splitext(audio_path)[0]
    out = stem + c.ext
    try:
        if os.path.exists(out):
            return out
        with open(out, "wb") as f:
            f.write(c.data)
        return out
    except OSError:
        return ""
