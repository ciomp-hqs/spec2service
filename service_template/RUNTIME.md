# RUNTIME.md — 生成代码（`app/`）必须遵守的约定

`runtime/` 是只读骨架，覆盖 `CONVENTIONS.md` 全部通用条款。`app/` 只写业务规则。
**通用检查一律不要自己实现**，声明即可，顺序由 runtime 强制。

## 1. 目录与装配

```
service/
  start.sh          # 固定，不用改
  runtime/          # 只读骨架，只 import 不修改
  app/
    main.py         # 必须提供 ROLES，并 import 各端点模块（import 即注册）
    <resource>.py   # 端点与业务规则
```

`app/main.py` 必须恰好导出：

```python
from runtime import Roles
from . import widgets          # noqa: F401  import 副作用即注册端点
ROLES = Roles(values=["member", "admin"], default="member")
```

## 2. 端点声明

```python
from runtime import route, RateLimit

@route("POST", "/bookings", roles=["member", "admin"],
       idempotent=True, rate_limit=RateLimit(limit=10, window_s=60),
       paginated=False, resolve=_visible_booking)
def create_booking(ctx, body):
    ...
```

| 参数 | 类型 | 含义 |
|---|---|---|
| `method` | `"GET"\|"POST"\|"PATCH"\|"PUT"\|"DELETE"` | 方法 |
| `path` | `str` | 路径；`{name}` 是路径参数，写入 `ctx.params` |
| `roles` | `list[str] \| None` | `None`=任意合法角色；不在列表 → `403 forbidden` |
| `idempotent` | `bool` | 启用 `Idempotency-Key`（§8） |
| `rate_limit` | `RateLimit \| None` | `RateLimit(limit, window_s, bucket=None)`；桶名默认 `"METHOD path"` |
| `resolve` | `fn(ctx) -> row \| None` | 路径资源解析；返回 `None` → `404`，结果放 `ctx.resource` |
| `paginated` | `bool` | 纯文档标记，不影响行为 |

同一 `(method, path)` 重复注册会抛 `ValueError`。路径匹配不区分尾部斜杠；路径匹配
但方法不匹配 → `404 not_found`。

## 3. runtime 强制的检查顺序（handler 无法绕过）

```
路由匹配 → 404      （未知路由；先于 401）
身份      → 401      X-User-Id 1–64 字符；X-Role 缺失用默认角色，非法 → 401
幂等重放探测         Idempotency-Key 长度非法 → 422；命中重放 → 直接返回首次响应
限流      → 429      在此占用名额（Retry-After 已算好）
请求体    → 400      空体 = {}；非法 JSON 或非对象 → 400
角色      → 403
路径资源  → 404      resolve(ctx) 返回 None
handler   → 422 / 409 （由 handler 抛）
```

顺序固定，不可配置。**429 位于 401 之后、400 之前**（理由见 `runtime/dispatch.py`
顶部注释）。`/__test__/*` 不校验身份、不限流、不幂等。

## 4. handler

签名固定 `handler(ctx, body)`，`body` 已是 `dict`（GET 为 `{}`）。返回值：

| 返回 | 结果 |
|---|---|
| `payload` | `200` + payload |
| `(status, payload)` | 指定状态码 |
| `(status, payload, headers)` | 附加响应头 |

抛错即错误响应：

| 抛 | 状态码 | code |
|---|---|---|
| `ValidationError(msg)` | 422 | `validation_error`（可 `code=...` 覆盖） |
| `ConflictError(code, msg, **extra)` | 409 | `code`；`extra` 进 `error` 对象 |
| `NotFoundError(msg)` | 404 | `not_found` |
| `ForbiddenError(msg)` | 403 | `forbidden` |

```python
raise ValidationError("start must be a valid instant")
raise ConflictError("booking_conflict", "overlaps an existing booking",
                    conflicting_booking_id=other["id"])
```

## 5. `ctx`

| 成员 | 含义 |
|---|---|
| `ctx.user_id` | 已校验的用户 id |
| `ctx.role` | 已校验的角色（缺省时是默认角色） |
| `ctx.require_role(*names)` | 补充角色检查，失败抛 403 |
| `ctx.now()` | **唯一**可用的当前时间（aware UTC，受 `/__test__/clock` 冻结） |
| `ctx.params` | 路径参数 dict |
| `ctx.q(name, default=None)` | 查询参数（单值） |
| `ctx.resource` | `resolve` 的返回值 |
| `ctx.page(rows, key=..., shape=...)` | keyset 分页，返回 `{"items", "next_cursor"}` |

## 6. 业务用到的原语

```python
from runtime import (store, new_id, parse_instant, format_instant,
                     ValidationError, ConflictError)

BOOKINGS = store.table("bookings", indexes=("room_id", "user_id", "status"))

BOOKINGS.insert({"id": new_id(), ...})         # 必带 "id"，重复抛 ValueError
BOOKINGS.get(id) / .all() / .count() / .delete(id)
BOOKINGS.update(id, status="cancelled")
BOOKINGS.by("room_id", rid)                    # 走索引
BOOKINGS.where(lambda r: r["status"] == "confirmed", user_id=uid)
BOOKINGS.sorted_by(key=lambda r: r["start"])   # 按 (key, id) 升序
```

* **时间**：输入 `parse_instant(value)`（失败自动 422）→ aware UTC `datetime`；
  输出 `format_instant(dt)` → `"2030-01-01T10:00:00Z"`。比较直接用 `datetime`。
  不要用 `datetime.now()` / `time.time()`。
* **ID**：`new_id()`，24 字符十六进制，码点升序 == 生成顺序。
* **分页**：

```python
@route("GET", "/bookings", paginated=True)
def list_bookings(ctx, body):
    rows = BOOKINGS.all() if ctx.role == "admin" else BOOKINGS.by("user_id", ctx.user_id)
    return ctx.page(rows, key=lambda r: r["start"], shape=shape_booking)
```

`ctx.page` 负责 `limit`（默认 20，1–100）、`cursor` 解码、排序 `(key, id)` 升序、
`next_cursor`（仅当后面确实没有数据时为 `null`）。传 `key=None` 表示按 id 排序；
`rows` 传**已过滤**的全量候选行。

## 7. 禁止

* 不要 import/读取 `X-User-Id`、`X-Role`、`Idempotency-Key`，不要自己发 401/400/403/404/429。
* 不要自己拼 `{"error": ...}`；只抛第 4 节的异常类。
* 不要在 handler 里返回 `Response` 之外的 HTTP 细节；不要写 `runtime/`。
* 不要在模块级保存**业务状态**（`store` 之外）；`/__test__/reset` 只清 `store`、
  限流和幂等表、时钟。表对象可以在模块级缓存（reset 后引用仍有效）。
