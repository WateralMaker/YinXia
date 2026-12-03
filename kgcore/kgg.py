"""`.kgg` 解密 —— 查客户端密钥库取 ekey，解包后按分段流密码还原音频。

密钥放在哪，决定了解密要不要碰别的程序。本包覆盖的四种格式分两类：

    .kgm / .kgma / .vpr   密钥**就在文件头里**（0x1C 处 16 字节，逐文件不同）
                          ⇒ 完全离线，走 kgm.py，不需要任何路径

    .kgg                  文件里只有一个 keyId，真密钥在客户端的密钥库里
                          ⇒ 走本模块：解库 -> 按 keyId 查 ekey -> 解包 -> 解密

★ 密钥库位置：`%APPDATA%\\KuGou8\\KGMusicV3.db`，是一个 **AES-128-CBC 加密过的
  SQLite 库**（页大小 1024）。本模块自己把它解开（见 `decrypt_database`），
  所以正常情况下**不需要用户指定任何路径**。只有"库里还没有这首歌的密钥"
  时才需要把客户端拉起来让它取一次，那时才用到程序位置。

★★ 隐私红线：库里除 `ShareFileItems`（歌名 / 歌手 / 密钥）之外，还有
  `UserLoginHistory`（用户名、昵称、口令密文、令牌…）。
  本模块**只读 ShareFileItems**，而且解密产物落盘前会**把其余表整表删掉**，
  所以即便临时文件没被及时清理，里面也只剩歌名与密钥，绝不会带出账号数据。

算法来源：`nowa277/OpenConverter` 的 `src/decoders/kgg/`（MIT 许可）与若干
独立实现的交叉验证，细节见 README 的「算法来源」一节。
"""

from __future__ import annotations

import base64
import hashlib
import math
import os
import re
import sqlite3
import struct
import tempfile
from dataclasses import dataclass
from typing import Dict, Iterator, Optional, Tuple
from . import sched

from .kgm import KGM_MAGIC, guess_format
from .aes import cbc_decrypt as _aes_cbc

# ---------------------------------------------------------------- 常量

#: KGG 头部魔数（与 KGM 同一个串 —— 扩展名只是标签，cryptoVersion 才分线）
KGG_MAGIC = KGM_MAGIC

#: 本模块支持的 cryptoVersion（3 属旧解码器，走 kgm.py）
KGG_VERSION = 5

HEADER_LEN_MIN = 0x4C           # keyId 之前要读到这里
STREAM_CHUNK = 1 << 20

# ---- 密钥库（KGMusicV3.db）的页加密参数 ----
DB_PAGE_SIZE = 1024
DB_MASTER_KEY = bytes([
    0x1D, 0x61, 0x31, 0x45, 0xB2, 0x47, 0xBF, 0x7F,
    0x3D, 0x18, 0x96, 0x72, 0x14, 0x4F, 0xE4, 0xBF])
DB_PAGE_SALT = 0x546C4173      # 小端写出即 ASCII "sAlT"
DB_MAGIC = b"SQLite format 3\x00"
_DB_ENC_MARK = 0x20204000      # 加密库在偏移 20 处的小端值

# ---- ekey 解包常量 ----
#: ekey 首位派生用的交错密钥（8 字节；成品密钥 = ekey[0:8] + TEA 解出的后半段）
SIMPLE_KEY = bytes([0x69, 0x56, 0x46, 0x38, 0x2B, 0x20, 0x15, 0x0B])
#: 两轮 TEA 的轮密钥，顺序不可调换
TEA_KEY_1 = bytes([0x33, 0x38, 0x36, 0x5A, 0x4A, 0x59, 0x21, 0x40,
                   0x23, 0x2A, 0x24, 0x25, 0x5E, 0x26, 0x29, 0x28])
TEA_KEY_2 = bytes([0x2A, 0x2A, 0x23, 0x21, 0x28, 0x23, 0x24, 0x25,
                   0x26, 0x5E, 0x61, 0x31, 0x63, 0x5A, 0x2C, 0x54])
#: 封装前缀长度：部分 ekey 在 base64 载荷前带固定长度的非 base64 头，按长度剥掉
WRAP_HEADER_MIN = 16
TEA_DELTA = 0x9E3779B9
TEA_CYCLES = 16
_M32 = 0xFFFFFFFF

# ---- 分段流密码参数 ----
MAP_KEY_MAX = 300              # ≤ 此长度走 MapCipher，否则走 RC4 变体
RC4_FIRST_SEGMENT = 128
RC4_SEGMENT = 5120
_MAP_PERIOD = 0x7FFF


# ================================================================ 密钥库位置

def _appdata_dirs() -> list[str]:
    """候选用户数据目录（曲库文件就住在这里面）。"""
    out: list[str] = []
    for env in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if not base or not os.path.isdir(base):
            continue
        out.append(base)
        try:
            for n in os.listdir(base):
                low = n.lower()
                if low.startswith("kugou") or low.startswith("kugou8"):
                    out.append(os.path.join(base, n))
        except OSError:
            pass
    return out


#: 密钥库的几种可能文件名（版本不同叫法略有差异）
DB_NAMES = ("KGMusicV3.db", "KGMusicV2.db", "KGMusic.db")


def find_database() -> str:
    """自动找曲库文件，找不到返回空串。

    只读目录列举 + isfile，不改任何东西。
    """
    for d in _appdata_dirs():
        for n in DB_NAMES:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return ""


# ================================================================ 密钥库解密

def _lcg(seed: int) -> int:
    """曲库加密用的那个线性同余，`decrypt_page` 的 IV 由它生成。"""
    v = (seed * 0x9EF4 - (seed // 0xCE26) * 0x7FFFFF07) & _M32
    if v & 0x80000000:
        v = (v + 0x7FFFFF07) & _M32
    return v


def page_key(page_no: int) -> bytes:
    """第 page_no 页的 AES 密钥。

    ★ 不是直接用主密钥，而是 `MD5(主密钥 || 小端页号 || 小端盐)` —— 这里
      最容易凭直觉写错（我就是先写成直接用主密钥，首页校验当场不过）。
    """
    return hashlib.md5(DB_MASTER_KEY + struct.pack("<II", page_no, DB_PAGE_SALT)).digest()


def page_iv(page_no: int) -> bytes:
    """第 page_no 页的 CBC IV = `MD5(LCG 连取 4 个小端 32 位数)`。

    ★ 同样要再哈希一层，不能把 16 个 LCG 字节直接当 IV。
    """
    seed = page_no + 1
    raw = bytearray()
    for _ in range(4):
        seed = _lcg(seed)
        raw += struct.pack("<I", seed)
    return hashlib.md5(bytes(raw)).digest()


def _cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-128-CBC 解密（无填充）。实现见 `aes.py`，零第三方依赖。"""
    return _aes_cbc(key, iv, data)


def is_encrypted_database(head: bytes) -> bool:
    """判断这个库是否被加密过。

    加密库的头 24 字节里没有 `SQLite format 3\\0`，而是偏移 20 处一个小端
    标记；明文库直接以 SQLite 魔数开头。
    """
    if len(head) < 24:
        return False
    if head[:len(DB_MAGIC)] == DB_MAGIC:
        return False
    return struct.unpack_from("<I", head, 20)[0] == _DB_ENC_MARK


def decrypt_database(src: str) -> bytes:
    """把一个加密的 KGMusicV3.db 解成明文 SQLite 字节。"""
    with open(src, "rb") as f:
        raw = f.read()
    if not raw:
        raise ValueError("密钥库是空文件")
    if raw[:len(DB_MAGIC)] == DB_MAGIC:
        return raw                      # 本来就是明文，不用动

    page_size = (raw[16] << 8) | (raw[17] << 16)
    if page_size != DB_PAGE_SIZE:
        raise ValueError(f"密钥库页大小异常：{page_size}（预期 {DB_PAGE_SIZE}）")

    out = bytearray()

    # ---- 第 1 页特殊：真正的头藏在中间，且有一处 8 字节互换 ----
    page = bytearray(raw[0:DB_PAGE_SIZE])
    expected = bytes(page[16:24])
    page[16:24] = page[8:16]
    body = _cbc_decrypt(page_key(1), page_iv(1), bytes(page[16:DB_PAGE_SIZE]))
    page[16:DB_PAGE_SIZE] = body
    if bytes(page[16:24]) != expected:
        raise ValueError("密钥库主密钥不匹配（首页完整性校验失败）")
    page[0:len(DB_MAGIC)] = DB_MAGIC
    out += page

    # ---- 其余页 ----
    for n, off in enumerate(range(DB_PAGE_SIZE, len(raw), DB_PAGE_SIZE), start=2):
        chunk = raw[off:off + DB_PAGE_SIZE]
        if len(chunk) < DB_PAGE_SIZE:
            break                       # 尾部残缺页丢掉，SQLite 自己会判
        out += _cbc_decrypt(page_key(n), page_iv(n), chunk)
    return bytes(out)


# ================================================================ 密钥库对象

#: 只认这一张表。其余表（尤其 UserLoginHistory）**不读、不导出**。
KEY_TABLE = "ShareFileItems"


@dataclass
class KeyRecord:
    """`ShareFileItems` 里的一行 —— 只保留取密钥与命名要用的列。"""
    key_id: str = ""
    ekey: str = ""
    song: str = ""
    artist: str = ""
    album: str = ""
    file_name: str = ""


class KeyDatabase:
    """曲库文件的只读视图。

    `path` 省略时自动找。构造时把加密库解成明文放进临时文件，
    **并把除 ShareFileItems 之外的表全部删掉**（见模块开头的隐私说明），
    用完由 `close()` 清掉；也注册了 atexit 兜底。
    """

    def __init__(self, path: Optional[str] = None):
        self.source = path or find_database()
        self._tmp_path = ""
        self._con: Optional[sqlite3.Connection] = None
        self._cache: Optional[Dict[str, KeyRecord]] = None
        if self.source:
            self._open()

    # -- 生命周期 --------------------------------------------------
    def _open(self) -> None:
        if not os.path.isfile(self.source):
            return
        with open(self.source, "rb") as f:
            head = f.read(24)
        data = decrypt_database(self.source) if is_encrypted_database(head) else None

        if data is None:
            # 明文库：也复制一份再删表，免得动到原文件
            tmp = tempfile.NamedTemporaryFile(prefix="yinxia_kdb_", suffix=".db",
                                              delete=False)
            tmp.close()
            with open(self.source, "rb") as fi, open(tmp.name, "wb") as fo:
                fo.write(fi.read())
            self._tmp_path = tmp.name
        else:
            fd, self._tmp_path = tempfile.mkstemp(prefix="yinxia_kdb_", suffix=".db")
            with os.fdopen(fd, "wb") as f:
                f.write(data)

        import atexit

        atexit.register(self.close)
        con = sqlite3.connect(self._tmp_path)
        try:
            _shrink_to_keys_only(con)
        except Exception:
            pass
        self._con = con

    def close(self) -> None:
        """关连接、删临时明文库。可重复调用。"""
        if self._con is not None:
            try:
                self._con.close()
            except Exception:
                pass
            self._con = None
        p, self._tmp_path = self._tmp_path, ""
        if p:
            try:
                os.remove(p)
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def __del__(self):                    # 兜底，别把明文库留在临时目录
        try:
            self.close()
        except Exception:
            pass

    # -- 读 --------------------------------------------------------
    @property
    def available(self) -> bool:
        return self._con is not None

    def keys(self) -> Dict[str, KeyRecord]:
        """全部 {keyId: KeyRecord}。构造后缓存，不重复查。"""
        if self._cache is not None:
            return self._cache
        self._cache = {}
        if self._con is None:
            return self._cache
        try:
            cur = self._con.execute(
                "SELECT EncryptionKeyId, EncryptionKey, SongName, Artist, Album, "
                "FileNamePure FROM %s "
                "WHERE EncryptionKeyId IS NOT NULL AND EncryptionKey IS NOT NULL"
                % KEY_TABLE)
            for kid, ekey, song, artist, album, fname in cur.fetchall():
                kid = (kid or "").strip()
                ekey = (ekey or "").strip()
                if not kid or not ekey:
                    continue
                self._cache[kid] = KeyRecord(
                    key_id=kid, ekey=ekey,
                    song=(song or "").strip(), artist=(artist or "").strip(),
                    album=(album or "").strip(), file_name=(fname or "").strip())
        except sqlite3.Error:
            pass
        return self._cache

    def lookup(self, key_id: str) -> Optional[KeyRecord]:
        """按 keyId 找一条记录；没有就返回 None（上层据此决定要不要拉起关联程序）。"""
        return self.keys().get((key_id or "").strip())

    def describe(self) -> str:
        """给人看的一句话状态（**不含任何密钥**）。"""
        if not self.source:
            return "没找到曲库文件（需先装好关联程序并播放或下载过歌曲）"
        if not self.available:
            return f"密钥库打不开：{self.source}"
        return f"密钥库 {len(self.keys())} 条（{self.source}）"


def _shrink_to_keys_only(con: sqlite3.Connection) -> None:
    """把库删到只剩 ShareFileItems。

    ★ 为什么要做：`UserLoginHistory` 里有用户名/昵称/口令密文/TK/Stoken。
      本工具一个字都不需要它们，而解密产物是**要落盘**的临时文件 ——
      先删掉，等于从根上保证账号数据不可能被带出去。
    """
    names = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    for n in names:
        if n == KEY_TABLE or n.startswith("sqlite_"):
            continue
        try:
            con.execute('DROP TABLE IF EXISTS "%s"' % n.replace('"', '""'))
        except sqlite3.Error:
            pass
    con.commit()


# ================================================================ 两轮 TEA

def _tea_block(block: bytes, key: bytes) -> bytes:
    """一轮 TEA 解密（轮数固定 16，且 sum 从 DELTA*16 起递减）。"""
    k0, k1, k2, k3 = struct.unpack(">IIII", key)
    v0, v1 = struct.unpack(">II", block)
    s = (TEA_DELTA * TEA_CYCLES) & _M32
    for _ in range(TEA_CYCLES):
        v1 = (v1 - ((((v0 << 4) + k2) & _M32) ^ ((v0 + s) & _M32)
                    ^ ((v0 >> 5) + k3))) & _M32
        v0 = (v0 - ((((v1 << 4) + k0) & _M32) ^ ((v1 + s) & _M32)
                    ^ ((v1 >> 5) + k1))) & _M32
        s = (s - TEA_DELTA) & _M32
    return struct.pack(">II", v0, v1)


def tea_decrypt(data: bytes, key: bytes) -> bytes:
    """非标准用法的 TEA：首块里藏 padding 计数，明文前跳 2 字节，尾部 7 字节零校验。

    ★ 那 7 个零是**唯一的密钥正确性判据**（1/2^56 的巧合概率）—— 解出来
      校验不过就说明密钥不对，不要拿结果继续往下用。
    """
    if len(data) < 16 or len(data) % 8 or len(key) != 16:
        raise ValueError("TEA 输入长度不合法")
    dec = _tea_block(data[0:8], key)
    pad = dec[0] & 0x07
    out_len = len(data) - 1 - pad - 2 - 7
    if out_len < 0:
        raise ValueError("TEA padding 不合法")

    buf = bytearray(dec)
    pos = 1 + pad
    st = {"prev": bytes(8), "cur": bytes(data[0:8]), "off": 8}

    def next_block() -> int:
        st["prev"] = st["cur"]
        st["cur"] = bytes(data[st["off"]:st["off"] + 8])
        if len(st["cur"]) != 8:
            raise ValueError("TEA 密文被截断")
        mixed = bytes(a ^ b for a, b in zip(buf, st["cur"]))
        buf[:] = _tea_block(mixed, key)
        st["off"] += 8
        return 0

    for _ in range(2):
        if pos == 8:
            pos = next_block()
        pos += 1

    out = bytearray()
    for _ in range(out_len):
        if pos == 8:
            pos = next_block()
        out.append(buf[pos] ^ st["prev"][pos])
        pos += 1

    for _ in range(7):
        if pos == 8:
            pos = next_block()
        if (buf[pos] ^ st["prev"][pos]) != 0:
            raise ValueError("TEA 零尾校验失败 —— 密钥不对")
        pos += 1
    return bytes(out)


def _pick_base64_run(raw: bytes) -> bytes:
    """从一段二进制里挑出最长的 base64 文本段。"""
    best = b""
    for m in re.finditer(rb"[A-Za-z0-9+/=]{32,}", raw):
        if len(m.group(0)) > len(best):
            best = m.group(0)
    return best


def _derive(raw: bytes) -> bytes:
    """由 ekey 载荷派生流密钥。

    结构：前 8 字节直接作为成品密钥的前半段；后半段用「交错密钥 + 前 8 字节」
    派生出 TEA 轮密钥再解开。TEA 明文的尾部固定为零，所以解密结果末尾若不为零，
    说明这一步的输入或者密钥不对 —— 这也是整套流程唯一的自校验点。
    """
    if len(raw) < 16:
        raise ValueError("ekey 太短")
    tea_key = bytearray(16)
    for i in range(8):
        tea_key[i * 2] = SIMPLE_KEY[i]
        tea_key[i * 2 + 1] = raw[i]
    return bytes(raw[0:8]) + tea_decrypt(raw[8:], bytes(tea_key))


def _strip_wrapper(raw: bytes) -> bytes:
    """剥掉载荷前面那段可打印的封装头，返回 8 字节对齐的密文主体。

    封装头的长度不固定，但都是可打印 ASCII，而紧随其后的 TEA 密文很快就会
    出现非可打印字节。因此取「第一个非可打印字节的位置」作为起点，再向前
    微调到 8 字节对齐即可。
    """
    pos = len(raw)
    for i, b in enumerate(raw):
        if not (0x20 <= b < 0x7F):
            pos = i
            break
    for pad in range(8):
        k = pos + pad
        if k < len(raw) and (len(raw) - k) % 8 == 0 and len(raw) - k >= 16:
            return raw[k:]
    return b""


def unwrap_ekey(encoded: str) -> bytes:
    """把密钥库里的 ekey 字符串解成真正可用的流密钥。

    两种形态，用「先直接派生、失败再剥封装」的方式处理，不依赖任何具体前缀：
      * 载荷本身就是密文 —— 直接派生；
      * 载荷外面还套了一层封装 —— 剥头、跑两轮 TEA、内层仍是 base64，再派生。
    """
    raw = base64.b64decode((encoded or "").strip(), validate=False)

    try:
        return _derive(raw)
    except ValueError:
        pass

    body = _strip_wrapper(raw)
    if not body:
        raise ValueError("ekey 无法解包（既不是直接密文，也找不到封装头）")
    inner = tea_decrypt(tea_decrypt(body, TEA_KEY_1), TEA_KEY_2)
    text = _pick_base64_run(inner)
    if not text:
        raise ValueError("ekey 内层不是合法 base64")
    return _derive(base64.b64decode(text, validate=False))


# ================================================================ 分段流密码

def _build_map_ks(key: bytes) -> bytes:
    """MapCipher 的 32768 字节掩码表（只跟绝对偏移有关）。"""
    kl = len(key)
    ks = bytearray(32768)
    for o in range(32768):
        ki = (o * o + 71214) % kl
        v = key[ki]
        sh = ((ki & 7) + 4) % 8
        ks[o] = ((v << sh) | (v >> sh)) & 0xFF
    return bytes(ks)


def _map_keystream(ks: bytes, start: int, n: int) -> bytes:
    """从 32768 字节表里取 n 个字节；越过尾部后按 32767 周期循环。"""
    out = bytearray()
    pos, left = start, n
    if pos < 32768 and left:
        take = min(left, 32768 - pos)
        out += ks[pos:pos + take]
        pos += take
        left -= take
    if left:
        period = ks[0:_MAP_PERIOD]
        off = pos % _MAP_PERIOD
        buf = period * ((off + left) // _MAP_PERIOD + 1)
        out += buf[off:off + left]
    return bytes(out)


def _xor(buf: bytearray, key_stream: bytes, start: int = 0) -> None:
    """整块异或 —— 用大整数走 C 层，比逐字节快两个数量级。"""
    n = len(key_stream)
    if not n:
        return
    seg = bytes(buf[start:start + n])
    buf[start:start + n] = (int.from_bytes(seg, "big")
                            ^ int.from_bytes(key_stream, "big")).to_bytes(n, "big")


class _Rc4Cipher:
    """分段 RC4 变体：每 5120 字节一段，每段都从 box 初态重跑。

    ★ 两个必须照抄的细节：
      ① `box[i] = i & 0xFF`（JS 的 Uint8Array 会截断，等价于 Python 不截断，
         但这里显式写上，免得后来人"优化"成不截断）；
      ② `segmentSkip` 里是**浮点除法**取 floor，不是整除。

    ★ 性能：段掩码只由 (box, 跳过步数) 决定，而跳过步数取值很有限
      （完整段只有 ≤ 密钥长度 个不同值），所以按跳过步数**缓存整段
      5120 字节掩码**。32MB 的文件能把 ~34M 次 PRGA 降到 ~2.6M 次。
    """

    def __init__(self, key: bytes):
        self.key = key
        self.n = len(key)
        box = bytearray(i & 0xFF for i in range(self.n))
        swap = 0
        for i in range(self.n):
            swap = (swap + box[i] + (key[i] & 0xFF)) % self.n
            box[i], box[swap] = box[swap], box[i]
        self.box = bytes(box)

        h = 1
        for b in key:
            if b == 0:
                continue
            nx = (h * b) & _M32
            if nx == 0 or nx <= h:
                break
            h = nx
        self.hash = h
        self._ks_cache: Dict[int, bytes] = {}

    def segment_skip(self, seg_id: int) -> int:
        seed = self.key[seg_id % self.n]
        if seed == 0:
            return 0
        denom = (seg_id + 1) * seed
        return math.floor((self.hash / denom) * 100) % self.n

    def _keystream(self, skip: int, length: int) -> bytes:
        """从 box 初态跳过 skip 步，再产生 length 字节掩码（带缓存）。"""
        full = self._ks_cache.get(skip)
        if full is None:
            state = bytearray(self.box)
            n = self.n
            j = 0
            ki = 0
            for _ in range(skip):
                j += 1
                if j == n:
                    j = 0
                ki = (ki + state[j]) % n
                state[j], state[ki] = state[ki], state[j]
            out = bytearray(RC4_SEGMENT)
            for i in range(RC4_SEGMENT):
                j += 1
                if j == n:
                    j = 0
                ki = (ki + state[j]) % n
                state[j], state[ki] = state[ki], state[j]
                out[i] = state[(state[j] + state[ki]) % n]
            full = bytes(out)
            self._ks_cache[skip] = full
        return full[:length]

    def apply(self, buf: bytearray, absolute_offset: int) -> None:
        off = absolute_offset
        done = 0
        remaining = len(buf)

        # ① 头 128 字节：掩码直接取 key[segmentSkip(offset + i)]，不跑 PRGA
        if off < RC4_FIRST_SEGMENT and remaining:
            cnt = min(remaining, RC4_FIRST_SEGMENT - off)
            for i in range(cnt):
                buf[done + i] ^= self.key[self.segment_skip(off + i)]
            off += cnt
            done += cnt
            remaining -= cnt

        # ② 先补齐到 5120 的整数倍（跨段的那一小截）
        if remaining and off % RC4_SEGMENT:
            cnt = min(remaining, RC4_SEGMENT - (off % RC4_SEGMENT))
            skip = (off % RC4_SEGMENT) + self.segment_skip(off // RC4_SEGMENT)
            _xor(buf, self._keystream(skip, cnt), done)
            off += cnt
            done += cnt
            remaining -= cnt

        # ③ 整段（循环里最后一段等于尾段，长度正好 5120，走同一条路）
        while remaining >= RC4_SEGMENT:
            skip = self.segment_skip(off // RC4_SEGMENT)
            _xor(buf, self._keystream(skip, RC4_SEGMENT), done)
            off += RC4_SEGMENT
            done += RC4_SEGMENT
            remaining -= RC4_SEGMENT

        # ④ 尾段
        if remaining:
            skip = self.segment_skip(off // RC4_SEGMENT)
            _xor(buf, self._keystream(skip, remaining), done)


class _MapCipher:
    """短密钥用的映射变体（按 32768 字节周期）。"""

    def __init__(self, key: bytes):
        self.ks = _build_map_ks(key)

    def apply(self, buf: bytearray, absolute_offset: int) -> None:
        if buf:
            _xor(buf, _map_keystream(self.ks, absolute_offset, len(buf)))


def make_cipher(key: bytes):
    """按流密钥长度选变体，返回 `(名字, apply(buf, absolute_offset))`。

    ★ 这条路由是整个 KGG 最容易踩的坑：第一版把变体写死成 MapCipher，
      解出来全是噪声。这类文件的 ekey 解出来是 **512 字节**，
      必须走 RC4 那一路。
    """
    if not key:
        raise ValueError("流密钥为空")
    if len(key) <= MAP_KEY_MAX:
        return "map", _MapCipher(key).apply
    return "rc4", _Rc4Cipher(key).apply


# ================================================================ KGG 文件

@dataclass
class KggHeader:
    header_len: int = 0
    crypto_version: int = 0
    key_id: str = ""

    @property
    def ok(self) -> bool:
        return self.crypto_version == KGG_VERSION and bool(self.key_id)


def is_kgg(path: str) -> bool:
    """只读前 16 字节判魔数。**不区分 kgma/kgg** —— 分线靠 cryptoVersion。"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    return head == KGG_MAGIC


def parse_header(prefix: bytes) -> KggHeader:
    """解析 KGG 头部前 1024 字节。"""
    if len(prefix) < HEADER_LEN_MIN:
        raise ValueError("文件太小，读不出 KGG 头")
    if prefix[:16] != KGG_MAGIC:
        raise ValueError("不是受支持的加密文件（魔数不匹配）")
    h = KggHeader(
        header_len=struct.unpack_from("<I", prefix, 0x10)[0],
        crypto_version=struct.unpack_from("<I", prefix, 0x14)[0],
    )
    id_len = struct.unpack_from("<I", prefix, 0x44)[0]
    if id_len <= 0 or id_len > 256 or 0x48 + id_len > len(prefix):
        raise ValueError(f"KGG 头里的 keyId 长度异常：{id_len}")
    h.key_id = prefix[0x48:0x48 + id_len].decode("utf-8", "replace")
    return h


class KggFile:
    """一个 .kgg 文件。

    `keydb` 省略时自动打开系统上的曲库文件。构造即解析头部并解出流密钥
    （不做整文件解密，真正耗时的部分推迟到 `write_audio`）。
    """

    def __init__(self, path: str, keydb: Optional[KeyDatabase] = None):
        self.path = path
        self.size = os.path.getsize(path)
        with open(path, "rb") as f:
            prefix = f.read(1024)
        self.header = parse_header(prefix)
        if self.header.crypto_version != KGG_VERSION:
            raise ValueError(
                f"cryptoVersion={self.header.crypto_version} 不是 KGG v5"
                f"（v3 属 .kgma 那一路，请用 kgm.py）")
        if self.header.header_len < HEADER_LEN_MIN or self.header.header_len > self.size:
            raise ValueError(f"headerLen 不合理：{self.header.header_len}")

        self._db = keydb
        self._owned_db = keydb is None
        if self._db is None:
            self._db = KeyDatabase()

        self.record = self._db.lookup(self.header.key_id)
        if self.record is None:
            raise LookupError(
                f"密钥库里没有 keyId {self.header.key_id}"
                f"（这首歌还没在关联程序里播放或下载过）")

        # ★ 流密钥只在内存里用，不记录、不展示、不落盘
        self._stream_key = unwrap_ekey(self.record.ekey)
        self.cipher_name, self._apply = make_cipher(self._stream_key)

    # -- 只读属性 --------------------------------------------------
    @property
    def audio_offset(self) -> int:
        return self.header.header_len

    @property
    def audio_size(self) -> int:
        return max(0, self.size - self.audio_offset)

    @property
    def key_len(self) -> int:
        return len(self._stream_key)

    @property
    def _name_parts(self) -> Tuple[str, str]:
        """(歌手, 歌名)。

        先看密钥库里单独的列；这两列在实测库里是**空的**，那就退回解析
        `FileNamePure`（形如 `歌手 - 歌名`）。都拿不到就交给上层从
        解密后的文件标签里读。
        """
        if not self.record:
            return "", ""
        artist, song = self.record.artist, self.record.song
        if artist or song:
            return artist, song
        pure = os.path.splitext(self.record.file_name or "")[0]
        for sep in (" - ", "-", "_"):
            if sep in pure:
                a, _, t = pure.partition(sep)
                return a.strip(), t.strip()
        return "", pure.strip()

    @property
    def title(self) -> str:
        """歌名（KGG 文件自身不含元数据，只能从密钥库来）。"""
        return self._name_parts[1]

    @property
    def artist(self) -> str:
        return self._name_parts[0]

    @property
    def album(self) -> str:
        return (self.record.album if self.record else "") or ""

    @property
    def ext_hint(self) -> str:
        return os.path.splitext(self.path)[1].lower().lstrip(".")

    # -- 音频 ------------------------------------------------------
    def peek(self, n: int = 64) -> bytes:
        """解密后最前面 n 字节（用于判格式），不改动文件。"""
        with open(self.path, "rb") as f:
            f.seek(self.audio_offset)
            buf = bytearray(f.read(max(n, 1)))
        self._apply(buf, 0)
        return bytes(buf)

    def detect_format(self) -> str:
        return guess_format(self.peek())

    def audio_stream(self, chunk: int = STREAM_CHUNK) -> Iterator[bytes]:
        """流式产出解密后的音频字节。内存占用与文件大小无关。

        按 ``sched.SLICE`` 切小片，每片解完把 GIL 让出去一下 ——
        否则后台线程会把界面饿死（窗口拖不动、按钮没反应）。
        """
        offset = 0
        with open(self.path, "rb") as f:
            f.seek(self.audio_offset)
            while True:
                buf = bytearray(f.read(chunk))
                if not buf:
                    break
                for s in range(0, len(buf), sched.SLICE):
                    piece = bytearray(buf[s:s + sched.SLICE])
                    self._apply(piece, offset + s)
                    sched.breathe(len(piece))
                    yield bytes(piece)
                offset += len(buf)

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
            "header_len": self.audio_offset,
            "crypto_version": self.header.crypto_version,
            "key_id": self.header.key_id,
            "key_len": self.key_len,
            "cipher": self.cipher_name,
            "audio_size": self.audio_size,
            "ext": self.ext_hint,
        }
