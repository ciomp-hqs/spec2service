"""ID 生成（CONVENTIONS.md §7）。

要求：字符串、不透明、全局唯一；规格里"按 id 排序"是**码点序**。

这里额外保证一条约定没要求、但能省掉下游大量麻烦的性质：

    **生成顺序 == 码点升序。**

做法是定长的 ``<24 位十六进制>``：前 16 位是单调递增的微秒计数器（取
``max(真实微秒, 上一个+1)``，保证同一微秒内并发也严格递增），后 8 位随机。
定长 + 只用 ``0-9a-f`` 这一个字符集，所以字符串比较等价于数值比较，不存在
``"10" < "9"`` 这种长度不等带来的反直觉。

用**真实时间**而不是服务时钟：服务时钟会被 ``/__test__/clock`` 冻结甚至往回拨，
拿它当 id 前缀会直接破坏单调性与唯一性。
"""

import os
import threading
import time

__all__ = ["new_id", "reset_sequence"]

_lock = threading.Lock()
_last = 0


def new_id():
    """返回一个 24 字符的十六进制 id，码点序与生成序一致。"""
    global _last
    with _lock:
        micros = time.time_ns() // 1000
        if micros <= _last:
            micros = _last + 1
        _last = micros
    return "%016x%s" % (micros, os.urandom(4).hex())


def reset_sequence():
    """仅供单测使用：不影响单调性（``reset`` 并不需要重置 id 序列）。"""
    global _last
    with _lock:
        _last = 0
