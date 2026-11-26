"""声明式路由注册。

``app/`` 里的端点只能用 ``@route(...)`` 声明"我是什么"，不能声明"我自己做哪些
通用检查"：所有通用检查的**执行与顺序**都在 ``runtime/dispatch.py`` 里，handler
拿到控制权时，身份、限流、请求体、角色、路径资源都已经处理完了。

    @route("POST", "/bookings", roles=["member", "admin"],
           idempotent=True, rate_limit=RateLimit(limit=10, window_s=60))
    def create_booking(ctx, body):
        ...
"""

import re

from .ratelimit import RateLimit

__all__ = ["Route", "Router", "router", "route", "Roles"]


class Roles:
    """规格定义的角色集合（CONVENTIONS.md §3 的"变量"部分）。"""

    __slots__ = ("values", "default")

    def __init__(self, values, default):
        values = list(values)
        if default not in values:
            raise ValueError("default role %r not in %r" % (default, values))
        self.values = values
        self.default = default

    def normalize(self, raw):
        """返回合法角色；``raw`` 为 ``None``（头缺失）用默认角色；非法返回 ``None``。"""
        if raw is None:
            return self.default
        return raw if raw in self.values else None


_PARAM_RE = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")


class Route:
    def __init__(self, method, path, handler, roles=None, idempotent=False,
                 rate_limit=None, paginated=False, resolve=None, auth=True,
                 name=None):
        self.method = method.upper()
        self.path = path
        self.handler = handler
        #: ``None`` = 任何合法角色都可以；否则不在列表里 → 403 forbidden。
        self.roles = list(roles) if roles else None
        self.idempotent = bool(idempotent)
        if rate_limit is not None and not isinstance(rate_limit, RateLimit):
            raise TypeError("rate_limit must be a RateLimit instance")
        self.rate_limit = rate_limit
        self.paginated = bool(paginated)
        #: ``resolve(ctx)`` 返回资源对象或 ``None``；``None`` → 404 not_found。
        #: 结果放在 ``ctx.resource``。用于"路径中的资源不存在，或调用者无权看到它"。
        self.resolve = resolve
        self.auth = bool(auth)
        self.name = name or getattr(handler, "__name__", "route")
        self.segments = [s for s in path.split("/") if s != ""]
        self.param_names = []
        for seg in self.segments:
            m = _PARAM_RE.match(seg)
            if m:
                self.param_names.append(m.group(1))

    @property
    def rate_limit_bucket(self):
        if self.rate_limit is None:
            return None
        return self.rate_limit.bucket or ("%s %s" % (self.method, self.path))

    def match(self, segments):
        """路径段匹配；成功返回路径参数 dict，否则 ``None``。"""
        if len(segments) != len(self.segments):
            return None
        params = {}
        for pat, got in zip(self.segments, segments):
            m = _PARAM_RE.match(pat)
            if m:
                params[m.group(1)] = got
            elif pat != got:
                return None
        return params

    def __repr__(self):
        return "<Route %s %s>" % (self.method, self.path)


class Router:
    def __init__(self):
        self._routes = []

    def add(self, route_obj):
        for r in self._routes:
            if r.method == route_obj.method and r.segments == route_obj.segments:
                raise ValueError("duplicate route: %s %s" % (r.method, r.path))
        self._routes.append(route_obj)
        # 静态段优先于参数段，避免 /bookings/{id} 抢掉 /bookings/summary。
        self._routes.sort(key=lambda r: (len(r.segments), r.path.count("{")))
        return route_obj

    def routes(self):
        return list(self._routes)

    def resolve(self, method, path):
        """返回 ``(route, params)``。

        * 完全没有路径匹配 → ``(None, None)``：未知路由 → 404 not_found（§2）。
        * 路径匹配但方法不匹配 → 同样 404：约定的错误表里没有 405。
        """
        segments = [s for s in path.split("/") if s != ""]
        for r in self._routes:
            params = r.match(segments)
            if params is not None and r.method == method.upper():
                return r, params
        return None, None

    def clear(self):
        self._routes = []


#: 进程级单例路由表。``@route`` 注册到这里。
router = Router()


def route(method, path, **options):
    """端点声明装饰器。被装饰的函数签名固定为 ``handler(ctx, body)``。

    返回值可以是：

    * ``payload``                → ``200`` + payload
    * ``(status, payload)``      → 指定状态码
    * ``(status, payload, headers)``
    """
    def decorator(fn):
        router.add(Route(method, path, fn, **options))
        return fn
    return decorator
