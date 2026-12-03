"""`.kgm` / `.kgma` / `.vpr` 解密（同一套字节级流密码）。

来源：`nowa277/OpenConverter` 的 `src/decoders/kgm.js`（MIT），
其自述为 `huangbao/MyKgmWasm` 的从零重写（未采用 unlock-music 那套内嵌大表方案）。
三张 272 字节掩码表由脚本从该参考文件**机器提取**，未经手工转抄。

文件结构：
    0x00..0x10   16 字节魔数（KGM 或 VPR）
    0x10..0x14   uint32 LE  headerLen
    0x14..0x1C   保留
    0x1C..0x2C   16 字节逐文件密钥（key[16] 恒为 0 ⇒ 实际按 17 字节用）
    0x2C..headerLen   保留
    headerLen..EOF    加密音频

★ 密钥就在文件里 ⇒ **完全离线**：不联网、不碰客户端、不读内存、不需要知道
  客户端装在哪。这是本包四种格式里最省事的一类。

实测（7 个样本）：`.kgma` 与 `.kgg` 用的是**同一个魔数** `7C D5 32 EB …`，
扩展名只是标签，真正的分线依据是 0x14 处的 cryptoVersion；headerLen 一律
1024；0x1C..0x2C 每首都是不同的随机 16 字节。

★ 历史混淆点：`7C D5 32 EB …` 这个串在早期资料里被当成「固定密钥」，
  在本实现里它**只用于识别格式**（真密钥从 0x1C 读）。两条路都留着以便对照。
"""

from __future__ import annotations

import os
import struct
from typing import Iterator, Optional

from . import sched

# ---------------------------------------------------------------- 常量

#: KGM / KGMA / KGG 共用的魔数
KGM_MAGIC = bytes(
    [0x7C, 0xD5, 0x32, 0xEB, 0x86, 0x02, 0x7F, 0x4B,
     0xA8, 0xAF, 0xA6, 0x8E, 0x0F, 0xFF, 0x99, 0x14]
)
#: VPR 魔数
VPR_MAGIC = bytes(
    [0x05, 0x28, 0xBC, 0x96, 0xE9, 0xE4, 0x5A, 0x43,
     0x91, 0xAA, 0xBD, 0xD0, 0x7A, 0xF5, 0x36, 0x31]
)
#: VPR 额外扰码（17 字节，短，可放心转抄）
VPR_MASK_DIFF = bytes(
    [0x25, 0xDF, 0xE8, 0xA6, 0x75, 0x1E, 0x75, 0x0E, 0x2F,
     0x80, 0xF3, 0x2D, 0xB8, 0xB6, 0xE3, 0x11, 0x00]
)

KEY_OFFSET = 0x1C
KEY_LEN = 0x10          # 16 字节；第 17 位恒 0
KEY_PERIOD = 17         # 密钥周期（含补的 0）
MASK_PERIOD = 272       # 272 = 16 * 17，三张表的长度
MASK_SHIFT = 4          # getMask 里 offset = pos >> 4
MIN_HEADER_LEN = 0x2C
HEADER_PROBE = 64
STREAM_CHUNK = 1 << 20

#: 三张 272 字节掩码表（由 _extract 脚本从参考实现机器提取）
MASK_V2_PRE_DEF = bytes.fromhex("b8d53db2e9af788c8333715176a0cd372f3e358da9be98b7e78c22ce5a61df686989fea5b6dea977fcc8bdbde56d3e5a36ef694ebee1e9661cf3d902b6f2129b44d06fb93589b6466d73820669c1edd785c230dfa262be792d62623d0d7ebe48892302a0e4d57551320253fd163a213b160fc3b2bbb3e2ba3a3d13ecf6014584a5700f93490c64cd31d5cc4c07019e001a2390bf881e3baba63ec47347107e3b5ebce30084ff09d4e0890f5b58704ffb65d85c531bd3c8c6bfef98b0504f0feae583588c282c8467cdd09e47db2750caf46363e8977f1b4b0cc2c1214ccc58f59452a3f3d3e068f40023f35e0a7b93ddab12b213e884d7a79f0f324c551d043652dc03f3f94e42e93d61ef7cb6b39350")
TABLE1 = bytes.fromhex("000000000000000000000000000000000001210161012101e101210161012101d223020242420202c2c2020242420202d3d3020363436303e3c3e3036343630394b494650404040484848484040404049595959504052505e585a585e5052505d6b696b6d6270606c6c68686c6c60606d7d79797d7d70607e7c7e787e7c7e70718381878183818e9080808080808080819191919191919190809290969092909da3a1a3a5a3a1a3ada2b0a0a4a4a0a0adbdb1b1b5b5b1b1bdbdb0a0b6b4b6b0b9cbc9c7c1c3c1c7c9cbc9c6d0c0c0c0c9d9d9d9d1d1d1d1d9d9d9d9d0c0d2d0ddebe9ebede3e1e3edebe9ebede2f0e0edfdf9f9fdfdf1f1fdfdf9f9fdfdf0e0f00200060002000e000200060002000f1")
TABLE2 = bytes.fromhex("000000000000000000000000000000000001230167012301ef01230167012301df21020246460202cece020246460202dede020365476503edcfed03654765039dbf9d63040404048c8c8c8c040404049c9c9c9c04052705eb8daf8deb052705dbbd9fbddb250606caca8e8ecaca0606dada9e9edada0607e9cbe98fe9cbe907193b197f193b19e70808080808080808181818181818181808092b096f092b09d7391b395f391b39d7290a0a4e4e0a0ad6d61a1a5e5e1a1ad6d60a0b6d4f6d0b95b7957b1d3f1d7b95b7956b0c0c0c0c949494941c1c1c1c949494940c0d2f0dd3b597b5d33d1f3dd3b597b5d32d0e0ed2d29696d2d21e1ed2d29696d2d20e0f00220066002200ee00220066002200fe")

#: x -> x ^ ((x & 0x0F) << 4)，只做一次、不循环
_T = bytes(((x ^ ((x & 0x0F) << 4)) & 0xFF) for x in range(256))


def get_mask(pos: int) -> int:
    """参考实现里的 getMask(pos) —— 保留原样以便与参考逐值比对。"""
    offset = pos >> MASK_SHIFT
    value = 0
    while offset >= 0x11:
        value ^= TABLE1[offset % MASK_PERIOD]
        offset >>= MASK_SHIFT
        value ^= TABLE2[offset % MASK_PERIOD]
        offset >>= MASK_SHIFT
    return MASK_V2_PRE_DEF[pos % MASK_PERIOD] ^ value


def _g(block_index: int) -> int:
    """getMask 里与 `pos % 272` 无关的那一半 —— 只随 `pos >> 4` 变化。

    对 16 个连续字节是同一个值，所以逐字节循环里可以缓存它。
    """
    value = 0
    off = block_index
    while off >= 0x11:
        value ^= TABLE1[off % MASK_PERIOD]
        off >>= MASK_SHIFT
        value ^= TABLE2[off % MASK_PERIOD]
        off >>= MASK_SHIFT
    return value


# ---------------------------------------------------------------- 判定 / 格式

def is_kgm(path: str) -> bool:
    """只读前 16 字节判断是不是受支持的加密文件（KGM / KGMA / KGG / VPR）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    return head == KGM_MAGIC or head == VPR_MAGIC


def guess_format(head: bytes) -> str:
    """按解密后的头部猜容器格式，返回**不带点**的扩展名。

    ★ 认不出返回 ""（**不**照搬参考实现「认不出就退回 mp3」那条）：
      静默产出一个扩展名不对的垃圾文件，比明确报错糟得多。
    """
    if len(head) >= 4 and head[:4] == b"fLaC":
        return "flac"
    if len(head) >= 3 and head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "mp3"                       # MPEG 帧同步
    if len(head) >= 4 and head[:4] == b"OggS":
        return "ogg"
    if len(head) >= 4 and head[:4] == b"RIFF":
        return "wav"
    if len(head) >= 4 and head[:4] == b"FRM8":
        return "dff"                       # DSD
    if len(head) >= 16 and head[:16] == bytes(
        [0x30, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11,
         0xA6, 0xD9, 0x00, 0xAA, 0x00, 0x62, 0xCE, 0x6C]
    ):
        return "wma"
    if len(head) >= 2 and head[0] == 0xFF and head[1] == 0xF1:
        return "aac"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "m4a"
    return ""


# ---------------------------------------------------------------- 解密

def decrypt_block(data: bytes, key: bytes, is_vpr: bool, start_offset: int) -> bytes:
    """解一段密文。`start_offset` 是这段数据在**音频体**里的全局起始位置。

    ★ 必须传全局位置，不能用缓冲区下标 —— 分块读取时最容易写错的地方。
    """
    n = len(data)
    out = bytearray(n)
    if not n:
        return bytes(out)

    predef = MASK_V2_PRE_DEF
    vpr = VPR_MASK_DIFF if is_vpr else None
    tx = _T

    ki = start_offset % KEY_PERIOD
    p272 = start_offset % MASK_PERIOD

    blk = start_offset >> MASK_SHIFT
    gv = _g(blk)
    # 距离下一个 16 字节块边界还有几个字节
    left = 16 - (start_offset & 0x0F)

    for i in range(n):
        v = tx[data[i] ^ key[ki]]
        v ^= tx[predef[p272] ^ gv]
        if vpr is not None:
            v ^= vpr[ki]
        out[i] = v

        ki += 1
        if ki == KEY_PERIOD:
            ki = 0
        p272 += 1
        if p272 == MASK_PERIOD:
            p272 = 0
        left -= 1
        if left == 0:
            left = 16
            blk += 1
            gv = _g(blk)

    return bytes(out)


# ---------------------------------------------------------------- 文件对象

class KgmFile:
    """一个加密音频文件。构造时只读头，不读音频。"""

    def __init__(self, path: str):
        self.path = path
        self.size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(MIN_HEADER_LEN)
        if len(head) < MIN_HEADER_LEN:
            raise ValueError(f"文件太小（{len(head)} < {MIN_HEADER_LEN}）")

        magic = head[:16]
        if magic == KGM_MAGIC:
            self.is_vpr = False
            self.magic_name = "KGM"
        elif magic == VPR_MAGIC:
            self.is_vpr = True
            self.magic_name = "VPR"
        else:
            raise ValueError("不是受支持的加密文件（魔数不匹配）")

        self.header_len = struct.unpack_from("<I", head, 0x10)[0]
        if self.header_len < MIN_HEADER_LEN or self.header_len > self.size:
            raise ValueError(f"headerLen 不合理：{self.header_len}")

        # ★ 音频密钥：读进内存当密钥用，**不记录、不展示、不落盘**
        self._key = bytes(head[KEY_OFFSET:KEY_OFFSET + KEY_LEN]) + b"\x00"

        self.audio_offset = self.header_len

    # -- 只读属性 --------------------------------------------------
    @property
    def audio_size(self) -> int:
        return max(0, self.size - self.audio_offset)

    @property
    def ext_hint(self) -> str:
        """按文件扩展名给的提示（只用于日志，不参与判定）。"""
        return os.path.splitext(self.path)[1].lower().lstrip(".")

    # -- 音频 ------------------------------------------------------
    def audio_stream(self, chunk: int = STREAM_CHUNK) -> Iterator[bytes]:
        """流式产出解密后的音频字节。内存占用与文件大小无关。

        按 ``sched.SLICE`` 再切小片解密，每片顺手把 GIL 让出去一下 ——
        否则后台线程会把界面饿死（窗口拖不动、按钮没反应）。
        """
        offset = 0
        with open(self.path, "rb") as f:
            f.seek(self.audio_offset)
            while True:
                buf = f.read(chunk)
                if not buf:
                    break
                for s in range(0, len(buf), sched.SLICE):
                    piece = buf[s:s + sched.SLICE]
                    yield decrypt_block(piece, self._key, self.is_vpr, offset + s)
                    sched.breathe(len(piece))
                offset += len(buf)

    def peek(self, n: int = HEADER_PROBE) -> bytes:
        """取解密后最前面 n 字节（用于判格式），不改动文件。"""
        with open(self.path, "rb") as f:
            f.seek(self.audio_offset)
            buf = f.read(max(n, 1))
        return decrypt_block(buf, self._key, self.is_vpr, 0)

    def detect_format(self) -> str:
        return guess_format(self.peek())

    def write_audio(self, out_path: str) -> int:
        """解密整段音频写到 out_path。先写 `.part` 再原子改名。"""
        part = out_path + ".part"
        written = 0
        try:
            with open(part, "wb") as fo:
                for blk in self.audio_stream():
                    fo.write(blk)
                    written += len(blk)
            os.replace(part, out_path)
        except BaseException:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
            raise
        return written

    # -- 诊断 ------------------------------------------------------
    def inspect(self) -> dict:
        """给人看的摘要。**不含密钥**。"""
        return {
            "path": self.path,
            "size": self.size,
            "magic": self.magic_name,
            "is_vpr": self.is_vpr,
            "header_len": self.header_len,
            "audio_offset": self.audio_offset,
            "audio_size": self.audio_size,
            "ext": self.ext_hint,
        }
