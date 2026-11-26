"""服务时钟（CONVENTIONS.md §6）。

**所有**业务逻辑的"当前时间"都必须走这里。runtime 不向 handler 暴露任何别的时间
来源：``ctx.now()`` 是 handler 唯一能拿到当前时刻的入口，所以生成代码即便想调
``datetime.now()`` 也没有理由那么做（也会被单测里的冻结时钟立刻抓出来）。
"""

import threading
from datetime import datetime

from .timeutil import UTC

__all__ = ["Clock", "clock"]


class Clock:
    def __init__(self):
        self._frozen = None
        self._lock = threading.Lock()

    def now(self):
        """当前时刻（aware UTC）。被 freeze 之后恒定返回冻结值。"""
        with self._lock:
            if self._frozen is not None:
                return self._frozen
        return datetime.now(UTC)

    def freeze(self, dt):
        """把时钟冻结在 ``dt``，直到下次 ``freeze`` 或 ``unfreeze``。"""
        with self._lock:
            self._frozen = dt.astimezone(UTC)

    def unfreeze(self):
        """恢复真实时间（``POST /__test__/reset`` 会调用）。"""
        with self._lock:
            self._frozen = None

    @property
    def is_frozen(self):
        with self._lock:
            return self._frozen is not None


#: 进程级单例。runtime 自己和 ``/__test__/clock`` 都用它。
clock = Clock()
