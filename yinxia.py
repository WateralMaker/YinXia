# -*- coding: utf-8 -*-
"""音匣 —— 命令行入口。

用法示例：
    python yinxia.py "某首歌.kgm"
    python yinxia.py "音乐目录" -o "输出目录"
    python yinxia.py "音乐目录" -o "输出目录" --keep
    python yinxia.py --help

不带参数运行会打开图形界面（未打包时等价于 `python yinxia_gui.py`）。
打包成 exe 后是窗口程序、没有控制台，所以 `--cli` 会把日志同时写进
`<exe 同级>\\yinxia_data\\logs\\cli_<时间>.log`，便于排查。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from kgcore import organize, pipeline                      # noqa: E402
from kgcore import __version__, __author__                 # noqa: E402

APP_TITLE = "音匣"
APP_VER = __version__


# ---------------------------------------------------------------- 输出

class _Tee:
    """把日志同时送到标准输出和文件；没有控制台时只写文件。"""

    def __init__(self, path: str = ""):
        self.fh = None
        if path:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                self.fh = open(path, "a", encoding="utf-8", newline="\n")
            except OSError:
                self.fh = None

    def __call__(self, msg: str = "") -> None:
        try:
            print(msg, flush=True)
        except Exception:
            pass
        if self.fh:
            try:
                self.fh.write(str(msg) + "\n")
                self.fh.flush()
            except OSError:
                pass

    def close(self) -> None:
        if self.fh:
            try:
                self.fh.close()
            except OSError:
                pass
            self.fh = None


def _log_path() -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = os.path.join(HERE, "yinxia_data", "logs")
    return os.path.join(base, f"cli_{stamp}.log")


# ---------------------------------------------------------------- 参数

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="yinxia",
        description=f"{APP_TITLE} V{APP_VER} —— 把加密音频转成通用格式。",
        epilog="不带任何参数运行会打开图形界面。",
    )
    p.add_argument("inputs", nargs="*", metavar="路径",
                   help="待转换的文件或文件夹（可给多个）")
    p.add_argument("-o", "--out", default="", metavar="目录",
                   help="输出目录；缺省是程序所在目录下的「输出」")
    p.add_argument("--single-dir", action="store_true",
                   help="所有文件平铺到输出目录，不按歌手/专辑分文件夹")
    p.add_argument("--no-singer", action="store_true", help="不按歌手分文件夹")
    p.add_argument("--no-album", action="store_true", help="不按专辑分文件夹")
    p.add_argument("--name-order", default=organize.NAME_ORDER_ARTIST,
                   choices=list(organize.NAME_ORDERS),
                   help="重命名顺序：artist-title=歌手 - 歌名（默认）；"
                        "title-artist=歌名 - 歌手")
    p.add_argument("-k", "--keep", dest="keep", action="store_true", default=True,
                   help="保留源文件（默认）")
    p.add_argument("--delete-source", dest="keep", action="store_false",
                   help="转换成功后删除源文件（默认不删；危险，慎用）")
    p.add_argument("--move-to", default="", metavar="目录",
                   help="转换成功后把源文件搬到这个目录（优先于删除）")
    p.add_argument("--no-cover", action="store_true",
                   help="不另存封面（默认就是不另存；要封面加 --cover）")
    p.add_argument("--cover", action="store_true",
                   help="另存封面：写进音频 + 另存同名图片")
    p.add_argument("--player-exe", "--kugou-exe", dest="player_exe",
                   default="", metavar="路径",
                   help="手动指定关联程序位置；缺省自动查找")
    p.add_argument("--dry-run", action="store_true",
                   help="只解析和校验，不写任何文件")
    p.add_argument("--no-verify", action="store_true",
                   help="写完不做无损自检（默认会重新读一遍输出，"
                        "确认采样率/声道/时长没变）")
    p.add_argument("--cli", action="store_true",
                   help="命令行模式（打包版没有控制台，日志会写到文件）")
    p.add_argument("-q", "--quiet", action="store_true", help="只输出结果摘要")
    p.add_argument("-V", "--version", action="version",
                   version=f"{APP_TITLE} V{APP_VER}")
    return p


# ---------------------------------------------------------------- 主流程

def run(args) -> int:
    log = _Tee(_log_path() if args.cli else "")

    if not args.inputs:
        log(f"{APP_TITLE} V{APP_VER} by {__author__}")
        log("没有指定输入。用 --help 看用法，或不带参数运行打开图形界面。")
        log.close()
        return 2

    out_root = args.out or os.path.join(HERE, "输出")
    out_root = os.path.abspath(out_root)

    log(f"{APP_TITLE} V{APP_VER} by {__author__}")
    log(f"输出目录：{out_root}")
    if args.dry_run:
        log("试运行：不会写入任何文件。")

    files = organize.scan(args.inputs)
    if not files:
        log("这些路径下没有找到可处理的文件"
            "（支持 .kgm / .kgma / .vpr / .kgg）。")
        log.close()
        return 2

    total = sum(f.size for f in files)
    log(f"找到 {len(files)} 个文件，共 {organize.human_size(total)}。")

    if args.no_singer or args.no_album:
        by_singer = False if (args.no_singer or args.single_dir) else True
        by_album = False if (args.no_album or args.single_dir) else True
    elif args.single_dir:
        by_singer = by_album = False
    else:
        by_singer = by_album = True

    pipe = pipeline.Pipeline(
        out_root=out_root,
        work_dir=HERE,
        by_singer=by_singer,
        by_album=by_album,
        rename=True,
        name_order=args.name_order,
        keep_original=bool(args.keep and not args.move_to),
        move_src_dir=args.move_to,
        keep_cover=bool(args.cover) and not args.no_cover,
        player_exe=args.player_exe,
        dry_run=args.dry_run,
        verify=not args.no_verify,
        log=(lambda m: None) if args.quiet else log,
    )

    t0 = time.time()
    try:
        rep = pipe.run(files)
    except KeyboardInterrupt:
        log("已中止。已经转换好的文件都保留在输出目录里。")
        log.close()
        return 130
    except Exception:
        log("处理过程中出错：")
        for line in traceback.format_exc().splitlines():
            log("  " + line)
        log.close()
        return 1
    finally:
        pass

    ok = [r for r in rep.items if r.ok]
    bad = [r for r in rep.items if not r.ok]
    log("")
    log(f"完成 {len(ok)} 个，失败 {len(bad)} 个，"
        f"用时 {time.time() - t0:.1f} 秒。")
    if ok:
        log(f"输出体积合计 {organize.human_size(sum(r.size_out for r in ok))}。")
    if bad:
        log("以下文件没能转换：")
        for r in bad:
            log(f"  {r.src}")
            log(f"    原因：{r.error}")

    log.close()
    return 0 if not bad else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        try:
            from yinxia_gui import main as gui_main
        except Exception:
            print(f"{APP_TITLE} V{APP_VER} by {__author__}", flush=True)
            print("没能在无参数模式下打开图形界面；请加参数运行，"
                  "或用 --help 看用法。", flush=True)
            return 2
        return gui_main()
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())