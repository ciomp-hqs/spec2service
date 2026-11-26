"""检查顺序的唯一实现处。

CONVENTIONS.md §4 规定"规格没有特别说明时，按以下顺序检查，返回第一个失败：
**401 → 400 → 403 → 404 → 422 → 409**"。这个顺序在这里被**强制**执行：handler
只有在前面全部通过之后才会被调用，所以生成代码无法绕过、也无法弄错顺序。

====================================================================
假设（必须写进代码注释）：429 在检查链中的位置
====================================================================
约定 §4 的检查顺序链里**没有** 429。我们把它定在 **401 之后、400 之前**。

理由：示例规格要求"所有通过身份校验的请求都计数，包括随后因 400/409/422 失败
的请求"，同时要求"401、429、幂等重放不计数"。如果 400 先于 429 判定，那么在已
经超限的状态下，一个请求体是坏 JSON 的请求会先得到 400 —— 而 400 是要计数的，
于是它会**继续消耗名额**；但按语义此刻任何请求都该被 429 挡住、且 429 不消耗
名额。两条要求直接自相矛盾。把 429 放在 400 之前，"超限后一切都不再消耗名额"
与"未超限时 400 也计数"同时成立，没有矛盾。
====================================================================

完整顺序：

1. 路由解析            —— 无匹配 → ``404 not_found``（§2 的未知路由）
2. 身份                —— ``X-User-Id`` / ``X-Role`` → ``401``（``/__test__/*`` 跳过）
3. 幂等重放探测（A 阶段，**不计入限流**）
4. 限流                —— ``429`` + ``Retry-After``，并在此占用名额
5. 请求体解析          —— ``400 invalid_json``
6. 角色                —— ``403 forbidden``
7. 路径资源解析        —— ``resolve(ctx)`` 返回 ``None`` → ``404 not_found``
8. handler             —— 自行抛 ``422`` / ``409``
9. 2xx 时写幂等记录

关于第 3 步的两个边界（约定未规定，这里的取舍写在这）：

* ``Idempotency-Key`` 长度不合法 → ``422 validation_error``（§8），这个检查放在
  A 阶段、**不计入限流**：key 的形状都不对，连作用域都算不出来，没法去判断它是
  不是一次重放，所以也不该让它消耗名额。
* A 阶段需要比较请求体才能确认是重放，此时如果请求体不是合法 JSON，就**不**在
  A 阶段报错，而是当作"不是重放"落到第 5 步 —— 这样 400 仍然按规格计入限流。
"""

import json

from .clock import clock
from .errors import (ApiError, ForbiddenError, InvalidJsonError, NotFoundError,
                     UnauthenticatedError, ValidationError)
from .idempotency import canonical_body, idempotency
from .pagination import decode_cursor, paginate, parse_limit
from .ratelimit import rate_limiter
from .routing import router

__all__ = ["Context", "Response", "handle_request"]

MAX_USER_ID_LEN = 64
MAX_IDEMPOTENCY_KEY_LEN = 64
TEST_PREFIX = "/__test__/"


class Response:
    __slots__ = ("status", "payload", "headers")

    def __init__(self, status, payload, headers=None):
        self.status = status
        self.payload = payload
        self.headers = dict(headers or {})


class Context:
    """handler 能拿到的全部上下文。

    刻意不暴露原始 socket、不暴露 ``datetime.now``、不暴露路由表：handler 想拿
    当前时间只有 ``ctx.now()``（服务时钟），想分页只有 ``ctx.page()``。
    """

    __slots__ = ("user_id", "role", "params", "query", "headers", "method",
                 "path", "route", "resource", "store", "_roles")

    def __init__(self, user_id, role, params, query, headers, method, path,
                 route, roles, store):
        self.user_id = user_id
        self.role = role
        self.params = params          # 路径参数，如 {"id": "..."}
        self.query = query            # dict[str, list[str]]
        self.headers = headers
        self.method = method
        self.path = path
        self.route = route
        self.resource = None          # route.resolve 的结果
        self.store = store
        self._roles = roles

    # ---------- 时间：唯一入口 ----------

    def now(self):
        """服务时钟的当前时刻（aware UTC）。业务逻辑只能用这个（§6）。"""
        return clock.now()

    # ---------- 角色 ----------

    @property
    def roles(self):
        return self._roles

    def is_role(self, *names):
        return self.role in names

    def require_role(self, *names):
        """handler 里的补充角色检查（声明式 ``roles=`` 不够用时）。"""
        if self.role not in names:
            raise ForbiddenError("role %r may not perform this operation" % self.role)

    # ---------- 查询参数 ----------

    def q(self, name, default=None):
        """取单个查询参数（重复出现时取第一个）。"""
        vals = self.query.get(name)
        if not vals:
            return default
        return vals[0]

    def has_q(self, name):
        return name in self.query

    # ---------- 分页 ----------

    def page(self, rows, key=None, shape=None, id_key="id", presorted=False):
        """keyset 分页（§9）。``limit`` / ``cursor`` 的校验与 422 都在这里。

        ``rows`` 是**已过滤**的全量候选行；除非 ``presorted=True``，这里会按
        ``(key(row), row[id_key])`` 升序排好再切片。
        """
        limit = parse_limit(self.q("limit"))
        cursor = decode_cursor(self.q("cursor"))
        if not presorted:
            if key is None:
                rows = sorted(rows, key=lambda r: r[id_key])
            else:
                rows = sorted(rows, key=lambda r: (key(r), r[id_key]))
        return paginate(rows, limit, cursor, key=key, id_key=id_key, shape=shape)


# ---------------------------------------------------------------- 身份

def _authenticate(headers, roles):
    user_id = headers.get("X-User-Id")
    if user_id is None or user_id == "" or len(user_id) > MAX_USER_ID_LEN:
        raise UnauthenticatedError("X-User-Id must be 1-64 characters")
    raw_role = headers.get("X-Role")
    role = roles.normalize(raw_role)
    if role is None:
        # 注意：取值不在规格定义内是 401，不是 403（§3）。
        raise UnauthenticatedError("X-Role %r is not a known role" % raw_role)
    return user_id, role


# ---------------------------------------------------------------- 请求体

def _parse_body(method, raw_body):
    """§2：``POST``/``PATCH`` 空体等同 ``{}``；非法 JSON 或非对象 → 400。

    ``GET``/``DELETE`` 等不带体的方法：请求体一律忽略，传 ``{}`` 给 handler。
    """
    if method not in ("POST", "PATCH", "PUT"):
        return {}
    if raw_body is None or raw_body.strip() == b"":
        return {}
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise InvalidJsonError("request body is not valid JSON")
    if not isinstance(parsed, dict):
        # 合法 JSON 但是数组/字符串/数字/true/null → 同样 400（§2）。
        raise InvalidJsonError("request body must be a JSON object")
    return parsed


def _try_parse_body(method, raw_body):
    """A 阶段用：解析失败返回 ``None`` 而不报错（见模块顶部注释）。"""
    try:
        return _parse_body(method, raw_body)
    except ApiError:
        return None


# ---------------------------------------------------------------- 主流程

def handle_request(method, path, query, headers, raw_body, roles, store):
    """把一个 HTTP 请求跑完通用检查链并调用 handler。返回 ``Response``。"""
    method = method.upper()

    # --- 1. 路由解析。未知路由 → 404 not_found（§2）。
    #
    # 假设：未知路由的 404 **先于** 401 判定。§4 的检查链描述的是"某个已知端点
    # 内部"的检查顺序；路径根本不存在时没有端点可言，而且 404 不泄露任何信息。
    matched, params = router.resolve(method, path)
    if matched is None:
        raise NotFoundError("no such route: %s %s" % (method, path))

    # --- 2. 身份（401）。/__test__/* 不需要身份（§3）。
    if matched.auth and not path.startswith(TEST_PREFIX):
        user_id, role = _authenticate(headers, roles)
    else:
        user_id, role = headers.get("X-User-Id"), None

    ctx = Context(user_id, role, params, query, headers, method, path,
                  matched, roles, store)

    # --- 3. 幂等重放探测（A 阶段，不计入限流）。
    idem_key = None
    if matched.idempotent:
        idem_key = headers.get("Idempotency-Key")
        if idem_key is not None:
            if len(idem_key) < 1 or len(idem_key) > MAX_IDEMPOTENCY_KEY_LEN:
                raise ValidationError("Idempotency-Key must be 1-64 characters")
            rec = idempotency.lookup(user_id, method, path, idem_key)
            if rec is not None:
                probe = _try_parse_body(method, raw_body)
                if probe is not None:
                    if canonical_body(probe) == rec.body_key:
                        # 重放：返回首次的状态码与响应体，无任何副作用（§8）。
                        return Response(rec.status, rec.payload,
                                        {"Idempotent-Replayed": "true"})
                    # 同 key 不同请求体。这是一次真实的失败请求，所以要计数，
                    # 于是先走限流检查（可能先得到 429），再报 422。
                    if matched.rate_limit is not None:
                        rate_limiter.consume(user_id, matched.rate_limit_bucket,
                                             matched.rate_limit, clock.now())
                    raise ValidationError("Idempotency-Key reused with a different body",
                                          code="idempotency_key_reused")

    # --- 4. 限流（429）。在这里占用名额，于是"通过身份校验的请求都计数（含随后
    #        400/409/422 失败的）"自动成立。见模块顶部关于 429 位置的假设。
    if matched.rate_limit is not None:
        rate_limiter.consume(user_id, matched.rate_limit_bucket,
                             matched.rate_limit, clock.now())

    # --- 5. 请求体解析（400）。
    body = _parse_body(method, raw_body)

    # --- 6. 角色（403）。
    if matched.roles is not None and role not in matched.roles:
        raise ForbiddenError("role %r may not perform this operation" % role)

    # --- 7. 路径资源解析（404）。
    if matched.resolve is not None:
        resource = matched.resolve(ctx)
        if resource is None:
            raise NotFoundError("resource not found")
        ctx.resource = resource

    # --- 8. handler：由它抛 422 / 409。
    result = matched.handler(ctx, body)
    status, payload, extra_headers = _normalize_result(result)

    # --- 9. 只记录 2xx（§8）。
    if matched.idempotent and idem_key is not None:
        idempotency.record(user_id, method, path, idem_key, body, status, payload)

    return Response(status, payload, extra_headers)


def _normalize_result(result):
    if isinstance(result, Response):
        return result.status, result.payload, result.headers
    if isinstance(result, tuple):
        if len(result) == 2:
            return result[0], result[1], {}
        if len(result) == 3:
            return result[0], result[1], dict(result[2] or {})
        raise TypeError("handler returned a tuple of unexpected length")
    return 200, result, {}
