"""手写的通用运行时：``CONVENTIONS.md`` 的全部条款都实现在这里。

**这个包是只读骨架。** 生成代码（``app/``）只允许 import 它，不允许修改它，工具层
会拒绝对 ``runtime/`` 的写入。所有通用 HTTP 行为 —— 身份校验、错误信封、检查顺序、
服务时钟、ID、幂等、keyset 分页、限流 —— 都已经封死在这里，``app/`` 没有"自己再
实现一遍"的空间，也没有绕过检查顺序的办法。

``app/`` 需要的全部对外 API 就是这个模块导出的名字，用法见 ``RUNTIME.md``。
"""

from .clock import clock
from .errors import (ApiError, ConflictError, ForbiddenError, InvalidJsonError,
                     NotFoundError, RateLimitedError, UnauthenticatedError,
                     ValidationError)
from .ids import new_id
from .pagination import DEFAULT_LIMIT, MAX_LIMIT
from .ratelimit import RateLimit
from .routing import Roles, route, router
from .server import make_server, serve
from .store import Store, Table, store
from .testctl import register_reset_hook, reset_all
from .timeutil import UTC, format_instant, parse_instant, try_parse_instant

__all__ = [
    # 声明式注册
    "route", "Roles", "RateLimit", "router",
    # 错误（app 只抛这几个）
    "ValidationError", "ConflictError", "NotFoundError", "ForbiddenError",
    "ApiError", "InvalidJsonError", "UnauthenticatedError", "RateLimitedError",
    # 存储
    "store", "Store", "Table",
    # 时间与 ID
    "clock", "parse_instant", "try_parse_instant", "format_instant", "UTC", "new_id",
    # 分页常量
    "DEFAULT_LIMIT", "MAX_LIMIT",
    # 启动与测试钩子
    "serve", "make_server", "reset_all", "register_reset_hook",
]
