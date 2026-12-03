# -*- coding: utf-8 -*-
"""把 CPU 让出来一点，顺便在解密途中响应「停止」。

纯 Python 的逐字节解密很占解释器锁（GIL）。真并行只能靠子进程（见
``worker.py``）；本模块负责另一件事：让解密循环有机会交出 GIL，并且在
每片交界处看一眼有没有被要求停止 —— 否则按了停止要等整首解完才有反应。
"""

import time

#: 每累计这么多字节处理一次（128 KB 在普通机器上约 10~20 ms）
SLICE = 128 * 1024

_acc = 0

#: 绑定后的「停止」事件
_stop = None


class Aborted(BaseException):
    """用户按了停止。

    特意继承 ``BaseException`` 而不是 ``Exception``：中途取消不是「这个
    文件转换失败」，不能被那些 ``except Exception`` 记成失败项。
    """


def breathe(nbytes: int) -> None:
    """累计到一片就让出 GIL；顺手检查有没有被要求停止。"""
    global _acc
    _acc += nbytes
    if _acc < SLICE:
        return
    _acc = 0
    if _stop is not None and _stop.is_set():
        raise Aborted()
    time.sleep(0)


def reset() -> None:
    """换文件时清零，避免上一首的余量算到下一首头上。"""
    global _acc
    _acc = 0


def bind_stop(ev) -> None:
    """挂上「停止」事件；传 None 解绑。"""
    global _stop
    _stop = ev