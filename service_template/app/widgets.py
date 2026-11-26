"""范例端点：玩具资源 ``widget``。会被生成内容替换。

===============================================================================
这是**范例**，不是 room-booking 的实现。它存在的理由只有两条：

1. 端到端证明 runtime 的声明式注册、检查顺序、分页、幂等、限流都真的通；
2. 作为 agent 生成 ``app/`` 时的参考范例 —— 看这一个文件就知道该怎么写。

写 ``app/`` 的规矩（完整版见 ../RUNTIME.md）：

* 通用检查一律**不要自己写**：身份（401）、限流（429）、请求体解析（400）、
  角色（403）、路径资源（404）都由 ``@route(...)`` 声明，runtime 按固定顺序做完
  才会调 handler。handler 里只写业务校验（抛 ``ValidationError``）和业务冲突
  （抛 ``ConflictError``）。
* 当前时间只能用 ``ctx.now()``。不要 import ``datetime.now`` / ``time.time``。
* 数据只放 ``store.table(...)``，这样 ``/__test__/reset`` 自动清得干净。
* id 只用 ``new_id()``。
* 时间输入用 ``parse_instant``，输出用 ``format_instant``。
===============================================================================
"""

from runtime import (ConflictError, NotFoundError, RateLimit, ValidationError,
                     format_instant, new_id, parse_instant, route, store)

# 表在模块级拿一次就行：reset() 清空行但保留表对象，引用一直有效。
# ``indexes`` 里的字段会建二级索引，``table.by(field, value)`` 走索引。
WIDGETS = store.table("widgets", indexes=("owner_id", "status"))


def shape(w):
    """对外形状。内部行可以带不想暴露的字段，所以响应体总是显式构造。"""
    return {
        "id": w["id"],
        "name": w["name"],
        "size": w["size"],
        "owner_id": w["owner_id"],
        "status": w["status"],
        "created_at": format_instant(w["created_at"]),
    }


# --------------------------------------------------------------- 业务校验

def _require_name(body):
    name = body.get("name")
    if not isinstance(name, str):
        raise ValidationError("name must be a string")
    name = name.strip()
    if not (1 <= len(name) <= 50):
        raise ValidationError("name must be 1-50 characters after trimming")
    return name


def _require_size(body):
    size = body.get("size")
    # 布尔是 int 的子类，规格里"布尔不算整数"是常见要求，所以显式排除。
    if not isinstance(size, int) or isinstance(size, bool):
        raise ValidationError("size must be an integer")
    if not (1 <= size <= 100):
        raise ValidationError("size must be between 1 and 100")
    return size


# --------------------------------------------------------------- 路径资源解析

def _visible_widget(ctx):
    """``resolve=`` 的回调：返回 ``None`` 时 runtime 抛 ``404 not_found``。

    "调用者无权看到它"也走 404（约定 §4），所以可见性判断就放在这里，而不是在
    handler 里抛 403。
    """
    w = WIDGETS.get(ctx.params["id"])
    if w is None:
        return None
    if ctx.role == "admin" or w["owner_id"] == ctx.user_id:
        return w
    return None


# --------------------------------------------------------------- 端点

@route("POST", "/widgets",
       roles=["member", "admin"],
       idempotent=True,
       rate_limit=RateLimit(limit=10, window_s=60))
def create_widget(ctx, body):
    """创建 widget。支持幂等；每用户 60 秒内最多 5 次。

    注意这里没有一行身份/限流/请求体/角色的代码 —— 全在装饰器里声明。
    """
    name = _require_name(body)
    size = _require_size(body)

    # 业务冲突（409）：名称（去空白后）完全重复。附加字段直接当关键字参数传，
    # runtime 会把它拼进 error 对象，例如 conflicting_widget_id。
    clashes = [w for w in WIDGETS.all() if w["name"] == name]
    if clashes:
        first = sorted(clashes, key=lambda w: w["id"])[0]
        raise ConflictError("duplicate_widget_name",
                            "a widget named %r already exists" % name,
                            conflicting_widget_id=first["id"])

    row = WIDGETS.insert({
        "id": new_id(),
        "name": name,
        "size": size,
        "owner_id": ctx.user_id,
        "status": "active",
        "created_at": ctx.now(),      # 唯一的时间来源：服务时钟
    })
    return 201, shape(row)


@route("GET", "/widgets", paginated=True)
def list_widgets(ctx, body):
    """分页列表。``member`` 只看自己的，``admin`` 看全部。

    ``ctx.page`` 负责 ``limit`` / ``cursor`` 的校验（422）、排序和 keyset 切片，
    handler 只需要给出"已过滤的全量候选行"和排序键。
    """
    if ctx.role == "admin":
        rows = WIDGETS.all()
    else:
        rows = WIDGETS.by("owner_id", ctx.user_id)

    status = ctx.q("status")
    if status is not None:
        rows = [w for w in rows if w["status"] == status]

    # 排序键 name（不区分大小写），同名时 runtime 自动按 id 升序兜底。
    return ctx.page(rows, key=lambda w: w["name"].lower(), shape=shape)


@route("GET", "/widgets/{id}", resolve=_visible_widget)
def get_widget(ctx, body):
    """``resolve`` 已经保证了存在且可见，handler 直接用 ``ctx.resource``。"""
    return 200, shape(ctx.resource)


@route("POST", "/widgets/{id}/retire", resolve=_visible_widget)
def retire_widget(ctx, body):
    """业务状态机：``active`` → ``retired``；已经 retired → 409。"""
    w = ctx.resource
    if w["status"] == "retired":
        raise ConflictError("already_retired", "widget is already retired")
    WIDGETS.update(w["id"], status="retired", retired_at=ctx.now())
    return 200, shape(w)


@route("PATCH", "/widgets/{id}", roles=["admin"], idempotent=True,
       rate_limit=RateLimit(limit=3, window_s=60),
       resolve=_visible_widget)
def rename_widget(ctx, body):
    """只有 admin 能改名 —— 用来演示 403 发生在 400 之后、404 之前。"""
    name = _require_name(body)
    WIDGETS.update(ctx.resource["id"], name=name)
    return 200, shape(ctx.resource)


@route("DELETE", "/widgets/{id}", roles=["admin"], resolve=_visible_widget)
def delete_widget(ctx, body):
    WIDGETS.delete(ctx.resource["id"])
    return 200, {"deleted": ctx.resource["id"]}


@route("POST", "/widgets/{id}/touch", resolve=_visible_widget)
def touch_widget(ctx, body):
    """返回服务时钟的当前时间，用来验证 ``/__test__/clock`` 的冻结对业务生效。"""
    at = ctx.now()
    WIDGETS.update(ctx.resource["id"], touched_at=at)
    return 200, {"id": ctx.resource["id"], "touched_at": format_instant(at)}


@route("POST", "/widgets/{id}/inspect", resolve=_visible_widget,
       rate_limit=RateLimit(limit=2, window_s=30, bucket="inspect"))
def inspect_widget(ctx, body):
    """共享限流桶的范例：多个端点可以用同一个 ``bucket`` 名字共用名额。"""
    return 200, {"id": ctx.resource["id"], "at": format_instant(ctx.now())}


@route("POST", "/widgets/{id}/boom", resolve=_visible_widget)
def boom(ctx, body):
    """永远 404 的分支，用来证明 handler 也能自己抛 404。"""
    raise NotFoundError("intentionally missing")


@route("POST", "/widgets/{id}/schedule", resolve=_visible_widget)
def schedule_widget(ctx, body):
    """时间字段的范例：输入用 ``parse_instant``（失败自动 422），输出用
    ``format_instant``（一律 UTC、无小数秒）。

    ``at`` 必须不早于服务时钟的当前时刻 —— 展示"比较按绝对时刻"。
    """
    at = parse_instant(body.get("at"), field="at")
    if at < ctx.now():
        raise ValidationError("at must not be in the past")
    WIDGETS.update(ctx.resource["id"], scheduled_at=at)
    return 200, {"id": ctx.resource["id"], "scheduled_at": format_instant(at)}
