"""错误类型：全部通用错误信封都从这里产生（CONVENTIONS.md §4）。

生成代码（``app/``）只负责 **抛出** ``ValidationError`` / ``ConflictError`` /
``NotFoundError`` / ``ForbiddenError``，信封的拼装、状态码、响应头一律由
runtime 负责，生成代码没有自己写 ``{"error": {...}}`` 的机会。
"""

__all__ = [
    "ApiError",
    "InvalidJsonError",
    "UnauthenticatedError",
    "ForbiddenError",
    "NotFoundError",
    "ValidationError",
    "ConflictError",
    "RateLimitedError",
]


class ApiError(Exception):
    """所有对外错误的基类。

    序列化成 ``{"error": {"code": ..., "message": ..., **extra}}``。
    ``extra`` 用于规格要求的附加字段，例如 ``conflicting_booking_id``。
    """

    status = 500
    code = "internal_error"

    def __init__(self, message=None, code=None, status=None, headers=None, **extra):
        self.message = message if message is not None else (code or self.code)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        self.extra = extra
        self.headers = dict(headers or {})
        super().__init__(self.message)

    def envelope(self):
        err = {"code": self.code, "message": self.message}
        # 附加字段不允许覆盖 code / message。
        for k, v in self.extra.items():
            if k not in ("code", "message"):
                err[k] = v
        return {"error": err}


class InvalidJsonError(ApiError):
    """400：请求体非空且不是合法 JSON 对象（CONVENTIONS.md §2）。"""

    status = 400
    code = "invalid_json"


class UnauthenticatedError(ApiError):
    """401：``X-User-Id`` 缺失/非法，或 ``X-Role`` 取值不在规格定义内（§3）。

    注意 ``X-Role`` 非法是 401 而不是 403：403 只用于"角色合法但无权执行"。
    """

    status = 401
    code = "unauthenticated"


class ForbiddenError(ApiError):
    """403：角色合法但无权执行该操作。"""

    status = 403
    code = "forbidden"


class NotFoundError(ApiError):
    """404：路径中的资源不存在，或调用者无权看到它。"""

    status = 404
    code = "not_found"


class ValidationError(ApiError):
    """422：字段校验失败；请求体中引用的资源不存在也算 422。

    规格可以指定别的 code，例如 ``ValidationError(code="idempotency_key_reused")``。
    """

    status = 422
    code = "validation_error"


class ConflictError(ApiError):
    """409：业务规则冲突。code 由规格指定，所以是必填参数。"""

    status = 409

    def __init__(self, code, message=None, **extra):
        super().__init__(message=message or code, code=code, **extra)


class RateLimitedError(ApiError):
    """429：超出限流。``Retry-After`` 由 runtime 的限流器算好后填进来。"""

    status = 429
    code = "rate_limited"

    def __init__(self, retry_after, message="rate limit exceeded"):
        super().__init__(message=message, headers={"Retry-After": str(int(retry_after))})
        self.retry_after = int(retry_after)
