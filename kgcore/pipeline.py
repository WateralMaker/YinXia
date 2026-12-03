# -*- coding: utf-8 -*-
"""批量转换流水线：扫描 → 解密 → 读标签 → 归档命名 → 补封面 → 处理原文件。

一条原则贯穿全篇：**只有输出文件已经落盘之后，才允许动源文件**。
任何一步失败都只把这一首标记为失败，不影响其余文件。
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from . import sched

from . import cover, kgg, kgm, meta as metamod, organize, player
from .names import scrub

#: 跨盘时临时目录的名字（放在输出盘根下的这个子目录里）
TMP_DIRNAME = "_yinxia_tmp"

#: 找同目录同名图片时认的扩展名
COVER_SIBLING_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")

#: 拉起客户端取密钥时，最多等它把密钥写进库多久（实测通常 3~8 秒）
FETCH_WAIT_S = 35.0        # 等客户端把密钥写进库的总时限
FETCH_RETRY_AT = 12.0      # 到这一步还没等到，就改用「文件关联」再打开一次
FETCH_POLL_S = 1.0         # 轮询间隔：每次都要重新解密一遍密钥库


def kugou_kind(path: str) -> str:
    """判断该走哪条解密路，返回 ``"kgm"`` / ``"kgg"`` / ``""``。

    ★ `.kgma` 与 `.kgg` **共用同一个魔数**，扩展名只是标签，真正分线的是
      偏移 0x14 处的小端 ``cryptoVersion``：3 = 密钥在文件头（离线），
      5 = 去密钥库查。所以这里绝不按扩展名分支 —— 用户手里的文件也可能标错。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(0x18)
    except OSError:
        return ""
    if len(head) < 0x18:
        return ""
    if head[:16] not in (kgm.KGM_MAGIC, kgm.VPR_MAGIC):
        return ""
    version = int.from_bytes(head[0x14:0x18], "little")
    return "kgg" if version == kgg.KGG_VERSION else "kgm"


def find_sibling_cover(src: str) -> Optional[cover.Cover]:
    """找源文件旁**同名**的图片当封面。

    ★ 只认严格同名（`某歌 - 某歌手.kgma` → `某歌 - 某歌手.jpg`），
      **不做** cover.jpg / folder.jpg 这类猜测：一个目录里几十首歌共用一张
      cover.jpg 时，猜错等于给每首歌都贴错封面，比没有封面更糟。
    """
    d = os.path.dirname(os.path.abspath(src))
    stem = organize.strip_quality_suffix(Path(src).stem)
    cands = []
    for e in COVER_SIBLING_EXTS:
        cands.append(os.path.join(d, stem + e))
        cands.append(os.path.join(d, os.path.basename(src) + e))
    for c in cands:
        if not os.path.isfile(c):
            continue
        try:
            with open(c, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if len(data) < 128:
            continue
        return cover.Cover(data=data)
    return None


def pick_tmp_dir(work_dir: str, out_root: str) -> str:
    """选解密临时文件放哪个目录。

    ★ 必须与最终输出**同一个盘**：归档用的是 ``os.replace``（同盘原子改名），
      而 Windows 上跨盘调用会直接报
      ``[WinError 17] 系统无法将文件移到不同的磁盘驱动器``。
      同盘时用工作目录；跨盘时只能落到输出盘，用完由调用方清掉。
    """
    wd = os.path.abspath(work_dir)
    od = os.path.abspath(out_root)
    if os.path.splitdrive(wd)[0].lower() == os.path.splitdrive(od)[0].lower():
        return wd
    return os.path.join(od, TMP_DIRNAME)


def _drop(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


@dataclass
class ItemResult:
    """单个文件的处理结果。"""

    src: str
    out: str = ""
    ok: bool = False
    error: str = ""
    ext: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    size_in: int = 0
    size_out: int = 0
    elapsed: float = 0.0
    kind: str = ""

    @property
    def name(self) -> str:
        return os.path.basename(self.src)


@dataclass
class Report:
    """整批结果。"""

    items: list[ItemResult] = field(default_factory=list)

    @property
    def ok(self) -> list[ItemResult]:
        return [r for r in self.items if r.ok]

    @property
    def failed(self) -> list[ItemResult]:
        return [r for r in self.items if not r.ok]

    @property
    def bytes_out(self) -> int:
        return sum(r.size_out for r in self.ok)


class Pipeline:
    """一套参数 + 一个进程内共用的密钥库句柄。

    参数说明：
        out_root        输出根目录
        work_dir        临时工作目录（留空则用输出目录）
        by_singer       按歌手分文件夹
        by_album        按专辑分文件夹
        rename          按标签重命名（关掉则沿用源文件名去后缀）
        keep_original   转换成功后保留源文件
        move_src_dir    非空则把源文件搬到这里，而不是删除
        keep_cover      另存封面（内嵌 + 另存同名图片），默认关
        player_exe      客户端主程序路径；库里没密钥时用它把密钥取回来
        dry_run         只跑流程、不写文件、不动源文件
    """

    def __init__(
        self,
        out_root: str,
        work_dir: str = "",
        by_singer: bool = True,
        by_album: bool = True,
        rename: bool = True,
        name_order: str = organize.NAME_ORDER_ARTIST,
        keep_original: bool = True,
        move_src_dir: str = "",
        keep_cover: bool = False,
        player_exe: str = "",
        dry_run: bool = False,
        verify: bool = True,
        log: Optional[Callable[[str], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        on_item_start: Optional[Callable[[int, organize.Found], None]] = None,
        on_item_done: Optional[Callable[[int, organize.Found, ItemResult], None]] = None,
        **legacy: str,
    ) -> None:
        # 旧参数名兼容：kugou_exe=（0.1.6 及以前的名字）
        kwargs_exe = legacy.pop("kugou_exe", "")
        if legacy:
            raise TypeError(f"未知参数：{', '.join(legacy)}")
        self.out_root = os.path.abspath(out_root)
        self.work_dir = os.path.abspath(work_dir) if work_dir else self.out_root
        self.by_singer = by_singer
        self.by_album = by_album
        self.rename = rename
        self.name_order = organize.normalize_name_order(name_order)
        self.keep_original = keep_original
        self.move_src_dir = os.path.abspath(move_src_dir) if move_src_dir else ""
        self.keep_cover = keep_cover
        self.dry_run = dry_run
        #: 写完之后重新读一遍输出文件，确认容器头与音频参数还在（无损自检）
        self.verify = verify
        self._log = log or (lambda _m: None)
        self._should_stop = should_stop or (lambda: False)
        #: 结构化进度回调：界面靠它们更新每行状态，不必去解析日志文本
        self._on_item_start = on_item_start or (lambda _i, _f: None)
        self._on_item_done = on_item_done or (lambda _i, _f, _r: None)

        #: 兼容旧参数名（0.1.6 及以前叫 kugou_exe，命令行 --kugou-exe 仍可用）
        player_exe = player_exe or kwargs_exe
        if player_exe:
            player.set_override(player_exe)
        self.player_exe = player_exe

        #: 源文件被占用时的待处理队列（整批结束后统一收尾）
        self.pending_delete: list[str] = []
        self.pending_move: list[tuple[str, str]] = []
        self._used_player = False
        self._db: Optional[kgg.KeyDatabase] = None
        self._db_error = ""

    # ------------------------------------------------------------ 工具
    def log(self, msg: str) -> None:
        self._log(scrub(msg))

    def _keydb(self) -> Optional[kgg.KeyDatabase]:
        """懒打开密钥库；打不开就记住原因，后面每首都直接报同一条错。"""
        if self._db is not None or self._db_error:
            return self._db
        try:
            self._db = kgg.KeyDatabase()
        except Exception as e:                       # 打不开不等于转换失败
            self._db_error = f"密钥库打开失败：{e}"
            return None
        return self._db

    def close(self) -> None:
        if self._db is not None:
            try:
                self._db.close()
            except Exception:
                pass
            self._db = None

    def __enter__(self) -> "Pipeline":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ 单文件
    def process_one(self, src: str, idx: int = 0, total: int = 0) -> ItemResult:
        t0 = time.time()
        r = ItemResult(src=src)
        try:
            r.size_in = os.path.getsize(src)
        except OSError:
            pass

        kind = kugou_kind(src)
        if not kind:
            r.error = "不是可识别的加密文件（魔数不符）"
            r.elapsed = time.time() - t0
            return r
        r.kind = kind

        if kind == "kgg":
            kf = self._open_kgg(src, r, t0)
            if kf is None:
                return r
        else:
            try:
                kf = kgm.KgmFile(src)
            except Exception as e:
                r.error = f"文件解析失败：{e}"
                r.elapsed = time.time() - t0
                return r

        fmt = kf.detect_format()
        if not fmt:
            r.error = "解出的音频头无法识别（文件可能损坏，或算法已变更）"
            r.elapsed = time.time() - t0
            return r
        real_ext = "." + fmt

        tmp_dir = pick_tmp_dir(self.work_dir, self.out_root)
        try:
            os.makedirs(tmp_dir, exist_ok=True)
        except OSError:
            tmp_dir = self.work_dir
        tmp_out = os.path.join(tmp_dir, f"_k{idx:04d}{real_ext}")

        try:
            n = kf.write_audio(tmp_out)
        except Exception as e:
            _drop(tmp_out)
            r.error = f"解密失败：{e}"
            r.elapsed = time.time() - t0
            return r
        finally:
            close = getattr(kf, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        r.size_out = n

        # 元数据以解出来的文件自带标签为准；缺项再用密钥库那几列兜底
        m = metamod.read_meta(tmp_out)
        title, artist, album = m.title, m.artist, m.album
        if kind == "kgg":
            title = title or getattr(kf, "title", "")
            artist = artist or getattr(kf, "artist", "")
            album = album or getattr(kf, "album", "")
        r.title, r.artist, r.album, r.ext = title, artist, album, real_ext

        dst = organize.target_path(
            self.out_root, src, real_ext,
            artist=artist, album=album, title=title,
            by_singer=self.by_singer, by_album=self.by_album,
            rename=self.rename, name_order=self.name_order,
        )
        dst = organize.unique_path(dst)

        if self.dry_run:
            _drop(tmp_out)
        else:
            organize.ensure_dir_for(dst)
            try:
                os.replace(tmp_out, dst)          # 同盘：原子改名，零拷贝
            except OSError:
                shutil.move(tmp_out, dst)
            self._attach_cover(src, dst)
            r.size_out = os.path.getsize(dst)
            if self.verify:
                why = self._verify_output(dst, m)
                if why:
                    # 输出已生成但读不出音频参数：算失败，且**不动源文件**
                    r.ok = False
                    r.error = why
                    r.out = dst
                    r.elapsed = time.time() - t0
                    return r

        r.ok = True
        r.out = dst
        r.elapsed = time.time() - t0
        self.log(f"    -> {dst}  ({r.size_out / 1048576:.1f} MB, {r.elapsed:.1f}s)")

        # 只有走到这里才允许动源文件
        self._dispose_original(src)
        return r

    def _open_kgg(self, src: str, r: ItemResult, t0: float):
        """打开一个 `.kgg`；库里没密钥就先拉起客户端取一次，再重试。"""
        db = self._keydb()
        if db is None:
            r.error = self._db_error or "找不到客户端密钥库"
            r.elapsed = time.time() - t0
            return None

        try:
            return kgg.KggFile(src, keydb=db)
        except LookupError as e:
            self.log(f"    {scrub(str(e))}")
        except Exception as e:
            r.error = f"文件解析失败：{e}"
            r.elapsed = time.time() - t0
            return None

        if not self._fetch_key(src):
            r.error = ("密钥库里没有这首歌的密钥，让客户端打开也没有取回来"
                       "（先在系统里把 .kgg 的打开方式绑定为 Kugo，"
                       "再确认这个账号能正常播放这首歌）")
            r.elapsed = time.time() - t0
            return None

        # ★ 取回密钥后必须换一份**新的**库快照：旧快照是解密那一刻的拷贝，
        #   客户端刚写进去的行它看不见（这个坑就是「等 20 秒仍说没有密钥」的根因）。
        try:
            self.close()
            db = self._keydb()
        except Exception:
            pass
        if db is None:
            r.error = self._db_error or "密钥库重新读取失败"
            r.elapsed = time.time() - t0
            return None

        try:
            return kgg.KggFile(src, keydb=db)
        except Exception as e:
            r.error = f"取回密钥后仍解不开：{e}"
            r.elapsed = time.time() - t0
            return None

    def _fetch_key(self, src: str) -> bool:
        """拉起客户端把这首歌的密钥写进库。

        ★ 这是整个程序**唯一**用到「客户端程序位置」的地方：`.kgm/.kgma/.vpr`
          的密钥在文件头，`.kgg` 的密钥通常早已在库里，都轮不到它。
        """
        if self.dry_run:
            self.log("    [dry-run] 跳过拉起客户端取密钥")
            return False

        if not player.is_installed():
            self.log("    客户端程序位置未知，无法取密钥")
            return False
        if not player.start():
            self.log("    客户端未启动且拉起失败")
            return False

        self._used_player = True
        if not player.play_file(src):
            self.log("    播放请求失败（客户端可能已在运行，下面改用文件关联再试一次）")

        try:
            with open(src, "rb") as f:
                want = kgg.parse_header(f.read(1024)).key_id
        except Exception:
            return False
        if not want:
            return False

        self.log(f"    已让客户端打开该文件，等它取回密钥（最多 {FETCH_WAIT_S:.0f}s）…")
        t0 = time.time()
        retried = False
        while time.time() - t0 < FETCH_WAIT_S:
            # ★ 每次都重新解密一份库：客户端是往原库里追加的，
            #   复用同一份快照永远读不到新行。
            db = self._refresh_db()
            if db is not None and db.lookup(want) is not None:
                self.log(f"    密钥已取回（{time.time() - t0:.1f}s）")
                return True
            if not retried and time.time() - t0 >= FETCH_RETRY_AT:
                retried = True
                self.log("    还没等到，改用系统文件关联再打开一次…")
                player.open_with_association(src)
            time.sleep(FETCH_POLL_S)
        self.log("    等待超时，密钥仍没进库")
        return False

    def _refresh_db(self) -> Optional[kgg.KeyDatabase]:
        """丢掉旧快照、重新解密一份密钥库（仍指向上次那个库文件）。"""
        src = getattr(self._db, "source", None)
        if getattr(self._db, "available", False) is False:
            src = None
        self.close()
        try:
            self._db = kgg.KeyDatabase(src or None)
        except Exception as e:
            self._db_error = f"密钥库打开失败：{e}"
            return None
        self._db_error = ""
        return self._db

    # ------------------------------------------------------------ 封面
    def _verify_output(self, dst: str, before: "metamod.TrackMeta") -> str:
        """写完再读一遍，确认这只是「换了个容器」而不是把音频改坏了。

        判据（任一不满足就返回原因）：
          * 文件在、且不为空
          * 容器头能解析，采样率读得出来
          * 采样率与通道数跟补封面之前**一致**（说明没有重新编码）
          * 时长没有明显缩短（说明没有截断）

        注意：这一步只检查**参数**，不做逐样本比对 —— 解密是否正确由
        调用方在解密阶段就用校验数据确认过了。
        """
        try:
            size = os.path.getsize(dst)
        except OSError as e:
            return f"输出文件不见了：{e}"
        if size <= 0:
            return "输出文件是空的"

        after = metamod.read_meta(dst)
        if after.sample_rate <= 0:
            return "输出文件读不出音频参数（容器可能已损坏）"
        if before.sample_rate and after.sample_rate != before.sample_rate:
            return (f"采样率变了（{before.sample_rate} → {after.sample_rate}），"
                    "不是无损转换")
        if before.channels and after.channels and after.channels != before.channels:
            return (f"声道数变了（{before.channels} → {after.channels}），"
                    "不是无损转换")
        if before.duration > 0 and after.duration > 0:
            tol = max(1.0, before.duration * 0.01)
            if abs(after.duration - before.duration) > tol:
                return (f"时长对不上（{before.duration:.1f}s → "
                        f"{after.duration:.1f}s），可能被截断")
        return ""

    def _attach_cover(self, src: str, dst: str) -> None:
        """把封面补回输出文件：内嵌进音频 + 另存一张同名图片。"""
        if not self.keep_cover:
            return
        try:
            art = cover.extract_cover(dst) or find_sibling_cover(src)
        except Exception as e:                    # 封面绝不该拖垮转换
            self.log(f"    封面读取失败（跳过）：{e}")
            return
        if not art:
            return

        try:
            embedded = cover.embed_cover(dst, art)
        except Exception:
            embedded = False
        try:
            exported = bool(cover.export_cover(dst, art))
        except Exception:
            exported = False

        kb = len(art.data) // 1024
        if embedded and exported:
            self.log(f"    封面已另存（内嵌 + 同名图片，{kb} KB）")
        elif embedded:
            self.log(f"    封面已内嵌（{kb} KB）")
        elif exported:
            self.log(f"    封面已另存为图片（{kb} KB，该格式不支持内嵌）")
        else:
            self.log(f"    读到封面但两种写法都失败（{kb} KB）")

    # ------------------------------------------------------------ 原文件
    def _dispose_original(self, src: str) -> None:
        """按设置处理源文件。

        ★ 当场删/搬**经常失败**：客户端可能正占着这个文件的句柄。这不是错误，
          是时机问题 —— 失败项进队列，整批跑完由 `flush_pending()` 统一重试。
          任何失败都只记一行日志、绝不抛异常：输出文件已经写好了，
          收尾失败不该把这一首判成失败。
        """
        if self.keep_original or self.dry_run:
            return

        if self.move_src_dir:
            try:
                organize.ensure_dir_for(os.path.join(self.move_src_dir, "_"))
                dst = organize.move_original(src, self.move_src_dir)
                self.log(f"    源文件已移到 {dst}")
            except OSError:
                self.pending_move.append((src, self.move_src_dir))
                self.log("    源文件暂时被占用，留到最后统一搬走")
            return

        try:
            os.remove(src)
            self.log("    源文件已删除")
        except OSError:
            self.pending_delete.append(src)
            self.log("    源文件暂时被占用，留到最后统一删除")

    @staticmethod
    def _remove_with_retry(path: str, tries: int = 6, gap: float = 0.6) -> bool:
        for _ in range(tries):
            if not os.path.exists(path):
                return True
            try:
                os.remove(path)
                return True
            except OSError:
                time.sleep(gap)
        return False

    def _move_with_retry(self, src: str, dst_dir: str, tries: int = 6,
                         gap: float = 0.6) -> bool:
        for _ in range(tries):
            if not os.path.exists(src):
                return True
            try:
                organize.ensure_dir_for(os.path.join(dst_dir, "_"))
                organize.move_original(src, dst_dir)
                return True
            except OSError:
                time.sleep(gap)
        return False

    def flush_pending(self, close_player: bool = True) -> dict:
        """整批收尾：先关客户端放锁，再删 / 搬剩下的源文件。"""
        if not (self.pending_delete or self.pending_move):
            return {"deleted": 0, "moved": 0, "failed": []}

        if close_player and self._used_player:
            if player.close():
                self.log("    已关闭客户端，等待它释放文件句柄…")
            time.sleep(0.8)

        failed: list[str] = []
        deleted = moved = 0
        for p in list(self.pending_delete):
            if self._remove_with_retry(p):
                deleted += 1
                self.log(f"    已删除 {p}")
            else:
                failed.append(p)
                self.log(f"    !! 删不掉（可能仍被占用）：{p}")
        for p, d in list(self.pending_move):
            if self._move_with_retry(p, d):
                moved += 1
                self.log(f"    已移走 {p}")
            else:
                failed.append(p)
                self.log(f"    !! 搬不动（可能仍被占用）：{p}")
        self.pending_delete.clear()
        self.pending_move.clear()
        return {"deleted": deleted, "moved": moved, "failed": failed}

    # ------------------------------------------------------------ 整批
    def run(self, files: list[organize.Found]) -> Report:
        rep = Report()
        total = len(files)
        tmp_dir = pick_tmp_dir(self.work_dir, self.out_root)
        try:
            for i, f in enumerate(files, 1):
                if self._should_stop():
                    self.log("    已按要求停止，剩下的文件没有处理。")
                    break
                self._on_item_start(i - 1, f)
                self.log(f"[{i}/{total}] {os.path.basename(f.path)}"
                         f"  ({f.size / 1048576:.1f} MB)")
                try:
                    item = self.process_one(f.path, i - 1, total)
                except sched.Aborted:
                    self.log("    已停止：当前文件没写完，半成品已经删掉。")
                    break
                rep.items.append(item)
                self._on_item_done(i - 1, f, item)
                if not item.ok:
                    self.log(f"    !! {scrub(item.error or '没有完成')}")
        finally:
            stats = self.flush_pending()
            if not files and os.path.isdir(tmp_dir) and tmp_dir != self.work_dir:
                _drop(tmp_dir)
            self.close()
        return rep