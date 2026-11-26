"""``/__test__/*`` 控制端点（CONVENTIONS.md §6）。

由 runtime 自己注册，``app/`` 既不需要也不应该实现它们。这三个端点一律不需要
身份（``auth=False``），也不限流、不幂等。
"""

from .clock import clock
from .errors import ValidationError
from .idempotency import idempotency
from .ratelimit import rate_limiter
from .routing import route
from .store import store
from .timeutil import format_instant, try_parse_instant

__all__ = ["register_reset_hook", "reset_all"]

#: ``app/`` 如果有不在 ``store`` 里的进程级状态，可以在这里登记清理函数。
#: 正常情况下用不到 —— 所有业务数据都该放 ``store``。
_reset_hooks = []


def register_reset_hook(fn):
    _reset_hooks.append(fn)
    return fn


def reset_all():
    """清空所有数据、限流计数、幂等记录，时钟恢复真实时间（§6）。"""
    store.reset()
    rate_limiter.reset()
    idempotency.reset()
    clock.unfreeze()
    for hook in _reset_hooks:
        hook()


@route("GET", "/__test__/health", auth=False)
def health(ctx, body):
    return 200, {"status": "ok"}


@route("POST", "/__test__/clock", auth=False)
def set_clock(ctx, body):
    """``{"now": "<时间>"}`` → ``200 {"now": "<UTC 时间>"}``，并冻结时钟。"""
    dt = try_parse_instant(body.get("now"))
    if dt is None:
        raise ValidationError("now must be a valid ISO 8601 instant with timezone")
    clock.freeze(dt)
    return 200, {"now": format_instant(dt)}


@route("POST", "/__test__/reset", auth=False)
def reset(ctx, body):
    reset_all()
    return 200, {"status": "reset"}
