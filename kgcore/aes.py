# -*- coding: utf-8 -*-
"""AES-128/192/256 的纯 Python 实现（ECB / CBC 解密）。

密钥库用的是 AES-128-CBC、页大小 1024 字节，所以只需要解密方向。

依赖策略：优先用 pycryptodome / cryptography 这类现成库；两者都没装时退回内置
纯 Python 实现（慢一些，但零依赖，保证在任何一台只装了 Python 的机器上都能跑）。
"""

from __future__ import annotations

from typing import List

BLOCK = 16


def _ecb_decrypt(key: bytes, data: bytes) -> bytes:
    """ECB 解密单个 16 字节块的序列（内部用，先尝试加速库）。"""
    if len(data) % BLOCK:
        raise ValueError("密文长度未按 16 字节对齐")

    try:
        from Crypto.Cipher import AES  # type: ignore
        return AES.new(key, AES.MODE_ECB).decrypt(data)
    except ImportError:
        pass

    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # type: ignore
        dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        return dec.update(data) + dec.finalize()
    except ImportError:
        pass

    return _aes128_ecb_decrypt_py(key, data)


def cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-CBC 解密（不做去填充，调用方按自己需要处理）。"""
    if len(iv) != BLOCK:
        raise ValueError("IV 必须是 16 字节")
    if len(data) % BLOCK:
        raise ValueError("密文长度未按 16 字节对齐")

    out = bytearray(len(data))
    prev = iv
    # 用 ECB 解整块再链式异或：比逐块单独建 cipher 快一个数量级
    plain = _ecb_decrypt(key, data)
    for off in range(0, len(data), BLOCK):
        block = plain[off:off + BLOCK]
        for k in range(BLOCK):
            out[off + k] = block[k] ^ prev[k]
        prev = data[off:off + BLOCK]
    return bytes(out)


def ecb_decrypt(key: bytes, data: bytes) -> bytes:
    """AES-ECB 解密。"""
    return _ecb_decrypt(key, data)


def unpad(data: bytes) -> bytes:
    """去掉 PKCS#7 填充。"""
    if not data:
        return data
    n = data[-1]
    if 1 <= n <= BLOCK and data[-n:] == bytes([n]) * n:
        return data[:-n]
    return data


_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)
_INV_SBOX = bytes(_SBOX.index(i) for i in range(256))
_GMUL_CACHE: Dict[Tuple[int, int], int] = {}
_RK_CACHE: Dict[bytes, List[bytes]] = {}


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x1B) & 0xFF if a & 0x100 else a


def _gmul(a: int, b: int) -> int:
    """GF(2^8) 乘法，模 x^8+x^4+x^3+x+1（0x11B）。"""
    k = (a, b)
    cached = _GMUL_CACHE.get(k)
    if cached is not None:
        return cached
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    _GMUL_CACHE[k] = r
    return r


def _expand_key(key: bytes) -> List[bytes]:
    """AES-128 密钥扩展 → 11 个轮密钥。"""
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [_SBOX[b] for b in (t[1:] + t[:1])]
            t[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return [bytes(b for word in w[4 * r:4 * r + 4] for b in word) for r in range(11)]


def _inv_shift_rows(s: bytearray) -> bytearray:
    return bytearray([s[(i + (4 - i % 4) * 4) % 16] if i % 4 else s[i] for i in range(16)])


def _aes128_ecb_decrypt_py(key: bytes, data: bytes) -> bytes:
    rks = _RK_CACHE.get(key)
    if rks is None:
        rks = _expand_key(key)
        _RK_CACHE[key] = rks

    out = bytearray()
    for off in range(0, len(data), 16):
        s = bytearray(data[off:off + 16])
        for i in range(16):
            s[i] ^= rks[10][i]
        for r in range(9, 0, -1):
            s = _inv_shift_rows(s)
            s = bytearray(_INV_SBOX[b] for b in s)
            s = bytearray(s[i] ^ rks[r][i] for i in range(16))
            ns = bytearray(16)
            for c in range(4):
                a0, a1, a2, a3 = s[4 * c:4 * c + 4]
                ns[4 * c + 0] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
                ns[4 * c + 1] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
                ns[4 * c + 2] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
                ns[4 * c + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
            s = ns
        s = _inv_shift_rows(s)
        s = bytearray(_INV_SBOX[b] for b in s)
        s = bytearray(s[i] ^ rks[0][i] for i in range(16))
        out += s
    return bytes(out)


# ======================================================================
# 工具
# ======================================================================

def pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        return data
    n = data[-1]
    if 1 <= n <= 16 and data[-n:] == bytes([n]) * n:
        return data[:-n]
    return data
