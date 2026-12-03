# -*- coding: utf-8 -*-
"""把转换搬到**另一个进程**里跑。

界面和转换都是纯 Python，放在同一个进程里只能轮流抢 GIL —— 解密占着解释器锁，
Tk 就必须等空档才能画一帧，表现出来就是「一开始转换，窗口就发木」。

拆成两个进程之后，这件事交给操作系统：界面进程和解密进程会被调度到不同的
核心上，界面线程再也不用等解密线程让锁。代价是两遍解释器启动（几百毫秒）。

协议：worker 往 stdout 写**一行一个 JSON**，GUI 侧读这些行来刷列表和日志。
stdin 收到一行 ``stop`` 就尽快收尾停下。
"""

import json
import os
import sys
import threading

from . import organize, pipeline, sched


def _emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv) -> int:
    if not argv:
        print("用法：--worker <job.json>", file=sys.stderr)
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    except Exception:                       # noqa: BLE001  老版本没有 reconfigure
        pass

    with open(argv[0], "r", encoding="utf-8") as f:
        job = json.load(f)

    stop = threading.Event()

    def watch():
        try:
            for line in sys.stdin:
                if line.strip() == "stop":
                    stop.set()
                    return
        except Exception:                   # noqa: BLE001
            return

    sched.bind_stop(stop)
    threading.Thread(target=watch, daemon=True).start()

    opts = dict(job.get("opts") or {})
    files = [organize.Found(path=p, size=os.path.getsize(p))
             for p in job.get("files") or []]

    def log(msg: str) -> None:
        _emit({"t": "log", "msg": msg})

    def on_start(i, _f):
        _emit({"t": "start", "i": i})

    def on_done(i, _f, r):
        _emit({"t": "done", "i": i, "ok": bool(getattr(r, "ok", False)),
               "elapsed": float(getattr(r, "elapsed", 0.0) or 0.0),
               "size": int(getattr(r, "size_out", 0) or 0)})

    try:
        pipe = pipeline.Pipeline(log=log, should_stop=stop.is_set,
                                 on_item_start=on_start,
                                 on_item_done=on_done, **opts)
        rep = pipe.run(files)
    except sched.Aborted:
        _emit({"t": "end", "ok": 0, "bad": 0, "aborted": True})
        return 0
    except Exception as e:                  # noqa: BLE001
        _emit({"t": "log", "msg": f"出错：{e}"})
        _emit({"t": "end", "ok": 0, "bad": len(files), "error": str(e)})
        return 1

    ok = sum(1 for r in rep.items if r.ok)
    _emit({"t": "end", "ok": ok, "bad": len(rep.items) - ok})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))