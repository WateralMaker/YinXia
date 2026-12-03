# -*- coding: utf-8 -*-
"""自检 —— 不需要任何真实音乐文件就能跑。

    python tests/verify.py

覆盖的是「算法管线接得对不对」，不是「表里的常数对不对」：
  1. 字节变换表 `_T` 是自逆的（同一张表加解密两用）
  2. 造一个假的 `.kgm` / `.vpr`，加密后再解回来，逐字节相同
     —— 顺带验证分块读取时「全局偏移」没有算错
  3. 分块解码（每块 1 字节 / 7 字节 / 大块）结果一致
  4. `.kgg` 头部解析：魔数、headerLen、cryptoVersion、keyId
  5. 两套流密码变体各自加密两遍能还原（XOR 性质）
  6. ekey 自校验：随机载荷必须被拒绝（尾部的零不是随便能凑出来的）
  7. 文件名清洗、体积格式化、日志脱敏等小工具

真实文件能不能解，取决于掩码表与参考实现是否一致 —— 那部分只能拿真样本验。
"""

from __future__ import annotations

import os
import random
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from kgcore import kgm, kgg, organize, names          # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok]   {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


# ---------------------------------------------------------------- 造样本

def _mask_at(pos: int) -> int:
    """与解码端同源的掩码（直接复用 get_mask，避免测试里另抄一份公式）。"""
    return kgm.get_mask(pos)


def encode_kgm(plain: bytes, key: bytes, is_vpr: bool = False) -> bytes:
    """按解码公式反推出来的加密端。

    解码： plain = T(cipher ^ key) ^ T(mask) [^ vpr]
    反推： cipher = key ^ T(plain ^ T(mask) [^ vpr])      （T 自逆）
    """
    tx = kgm._T
    vpr = kgm.VPR_MASK_DIFF
    k17 = bytes(key) + b"\x00"          # 与解码端一致：第 17 位恒 0
    out = bytearray(len(plain))
    for i, p in enumerate(plain):
        pos = i
        ki = pos % kgm.KEY_PERIOD
        k = tx[_mask_at(pos)]
        if is_vpr:
            k ^= vpr[ki]
        out[i] = k17[ki] ^ tx[p ^ k]
    return bytes(out)


def make_fake(path: str, plain: bytes, key: bytes, is_vpr: bool = False) -> None:
    magic = kgm.VPR_MAGIC if is_vpr else kgm.KGM_MAGIC
    header = bytearray(1024)
    header[0:16] = magic
    struct.pack_into("<I", header, 0x10, len(header))
    struct.pack_into("<I", header, 0x14, 3)
    header[kgm.KEY_OFFSET:kgm.KEY_OFFSET + 16] = key
    with open(path, "wb") as fh:
        fh.write(bytes(header))
        fh.write(encode_kgm(plain, key, is_vpr))


# ---------------------------------------------------------------- 各段自检

def t_involution() -> None:
    print("[1] 字节变换表自逆")
    tx = kgm._T
    ok = all(tx[tx[x]] == x for x in range(256))
    check("T(T(x)) == x 对全部 256 个取值成立", ok)
    check("T 是置换（256 个值互不相同）", len(set(tx)) == 256)


def t_kgm_roundtrip() -> None:
    print("[2] .kgm / .vpr 造样本并按解码器解回")
    rnd = random.Random(20261202)
    key = bytes(rnd.randrange(256) for _ in range(16))

    plain = bytearray(b"fLaC" + bytes(rnd.randrange(256) for _ in range(9000)))
    plain[4:8] = b"\x00\x00\x00\x22"

    tmpdir = tempfile.mkdtemp(prefix="yinxia_verify_")
    for is_vpr, ext in ((False, ".kgm"), (True, ".vpr")):
        src = os.path.join(tmpdir, "sample" + ext)
        make_fake(src, bytes(plain), key, is_vpr)
        f = kgm.KgmFile(src)
        check(f"{ext} 头部长度 = 1024", f.header_len == 1024, str(f.header_len))
        check(f"{ext} 音频体大小 = 明文大小",
              f.audio_size == len(plain), f"{f.audio_size} vs {len(plain)}")
        got = b"".join(f.audio_stream(4096))
        check(f"{ext} 解出的字节与原文完全一致", got == bytes(plain),
              f"长度 {len(got)} vs {len(plain)}")
        check(f"{ext} 识别出容器格式 = flac", f.detect_format() == "flac",
              f.detect_format())

    # 分块大小不影响结果（全局偏移有没有算错，一测就知道）
    src = os.path.join(tmpdir, "chunk.kgm")
    make_fake(src, bytes(plain), key, False)
    sizes = (1, 7, 15, 16, 17, 271, 272, 273, 4095, 65536)
    for n in sizes:
        f = kgm.KgmFile(src)
        got = b"".join(f.audio_stream(n))
        check(f"分块 {n} 字节时结果一致", got == bytes(plain))

    # 直接按任意全局起点解一段密文，也要对
    f = kgm.KgmFile(src)
    with open(src, "rb") as fh:
        fh.seek(f.audio_offset)
        cipher = fh.read()
    k17 = bytes(key) + b"\x00"
    for off in (0, 1, 15, 16, 17, 271, 272, 273, 1000, 8000, 8001):
        seg = kgm.decrypt_block(cipher[off:off + 64], k17, False, off)
        check(f"起点 {off} 处单独解 64 字节一致", seg == bytes(plain[off:off + 64]))

    for name in os.listdir(tmpdir):
        os.remove(os.path.join(tmpdir, name))
    os.rmdir(tmpdir)


def t_kgg_header() -> None:
    print("[3] .kgg 头部解析")
    key_id = "0123456789abcdef0123456789abcdef"
    head = bytearray(1024)
    head[0:16] = kgg.KGG_MAGIC
    struct.pack_into("<I", head, 0x10, 1024)
    struct.pack_into("<I", head, 0x14, 5)
    struct.pack_into("<I", head, 0x18, 0xFFFFFFFF)
    struct.pack_into("<I", head, 0x44, len(key_id))
    head[0x48:0x48 + len(key_id)] = key_id.encode()

    h = kgg.parse_header(bytes(head))
    check("headerLen = 1024", h.header_len == 1024, str(h.header_len))
    check("cryptoVersion = 5", h.crypto_version == 5, str(h.crypto_version))
    check("keyId 解析正确", h.key_id == key_id, h.key_id)

    try:
        bad = bytearray(head)
        struct.pack_into("<I", bad, 0x44, 9999)
        kgg.parse_header(bytes(bad))
        check("畸形 keyId 长度被拒绝", False, "没有抛异常")
    except ValueError:
        check("畸形 keyId 长度被拒绝", True)

    try:
        kgg.parse_header(b"\x00" * 200)
        check("魔数不对时被拒绝", False, "没有抛异常")
    except ValueError:
        check("魔数不对时被拒绝", True)


def t_ciphers() -> None:
    print("[4] 两套流密码变体")
    rnd = random.Random(7)
    for label, klen in (("短密钥 → 映射变体", 200), ("长密钥 → 分段变体", 512)):
        key = bytes(rnd.randrange(256) for _ in range(klen))
        name, apply = kgg.make_cipher(key)
        check(f"{label}：变体选择 = {name}",
              (name == "map") == (klen <= kgg.MAP_KEY_MAX), name)
        for off in (0, 1, 127, 128, 129, 5119, 5120, 5121, 300000):
            src = bytes(rnd.randrange(256) for _ in range(300))
            buf = bytearray(src)
            apply(buf, off)
            changed = bytes(buf) != src
            apply(buf, off)
            check(f"{label}：偏移 {off} 处加密两遍还原",
                  changed and bytes(buf) == src)


def t_ekey_selfcheck() -> None:
    print("[5] ekey 自校验")
    rnd = random.Random(11)
    noise = bytes(rnd.randrange(256) for _ in range(528))
    try:
        key = kgg._derive(noise)
        check("随机载荷被拒绝（尾部七个零不可能凑巧）", False,
              f"居然返回了 {len(key)} 字节")
    except ValueError:
        check("随机载荷被拒绝（尾部七个零不可能凑巧）", True)

    try:
        kgg._derive(b"\x00" * 4)
        check("过短的载荷被拒绝", False, "没有抛异常")
    except ValueError:
        check("过短的载荷被拒绝", True)


def t_small_utils() -> None:
    print("[6] 小工具")
    check("体积：0 字节", organize.human_size(0) == "0 B", organize.human_size(0))
    check("体积：1.5 MB", organize.human_size(1572864) == "1.50 MB",
          organize.human_size(1572864))
    check("体积：2 GB", organize.human_size(2 * 1024 ** 3) == "2.00 GB",
          organize.human_size(2 * 1024 ** 3))

    check("文件名：去掉非法字符",
          names.safe_name('a/b\\c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j",
          names.safe_name('a/b\\c:d*e?f"g<h>i|j'))
    check("文件名：全是非法字符时有兜底",
          names.safe_name('///') != "", repr(names.safe_name('///')))
    check("文件名：去掉音质后缀",
          names.strip_quality_suffix("某首歌_SQ") == "某首歌",
          names.strip_quality_suffix("某首歌_SQ"))

    check("分层描述：两者都开", organize.folder_mode_desc(True, True) == "歌手/专辑",
          organize.folder_mode_desc(True, True))
    check("分层描述：两者都关", organize.folder_mode_desc(False, False) == "不建子文件夹",
          organize.folder_mode_desc(False, False))

    dirty = "路径 C:\\Users\\某人\\歌曲 手机 13800001111 邮箱 a@b.com"
    clean = names.scrub(dirty)
    check("脱敏：手机号被抹掉", "13800001111" not in clean, clean)
    check("脱敏：邮箱被抹掉", "a@b.com" not in clean, clean)
    check("脱敏：普通文字保留", "歌曲" in clean, clean)


def main() -> int:
    print(f"音匣自检（Python {sys.version.split()[0]}）\n")
    t_involution()
    t_kgm_roundtrip()
    t_kgg_header()
    t_ciphers()
    t_ekey_selfcheck()
    t_small_utils()
    print(f"\n通过 {PASS} 项，失败 {FAIL} 项。")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())