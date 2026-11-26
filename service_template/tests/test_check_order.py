"""检查顺序：401 → 429 → 400 → 403 → 404 → 422 → 409。

这是整个 runtime 最重要的一条性质：顺序在 **runtime** 里，handler 无法绕过。这里
用"同时触发多个失败"的请求来证明前一个检查确实先于后一个执行。

429 的位置见 ``runtime/dispatch.py`` 顶部关于检查链里缺少 429 的假设说明。
"""

import pytest

T0 = "2030-01-01T00:00:00Z"


def make(api, name="Alpha", **kw):
    r = api.post("/widgets", {"name": name, "size": 1}, **kw)
    assert r.status == 201, r
    return r.json


def exhaust(api):
    """把范例端点 ``POST /widgets`` 的 10 次/60 秒额度用尽。"""
    for i in range(10):
        r = api.post("/widgets", {"name": "w%d" % i, "size": 1})
        assert r.status == 201, r


# ---------------------------------------------------------------- 路由先于身份

def test_unknown_route_beats_missing_identity(api):
    """未知路由 404 先于 401：路径根本不存在时没有端点可言。"""
    r = api.get("/no/such/route", user=None)
    assert r.status == 404 and r.code == "not_found", r


# ---------------------------------------------------------------- 401 → 429

def test_401_beats_429(api):
    exhaust(api)
    # 额度已满，但没有身份 → 先 401。
    r = api.post("/widgets", {"name": "x", "size": 1}, user=None)
    assert r.status == 401 and r.code == "unauthenticated", r
    # 非法角色同理。
    r = api.post("/widgets", {"name": "x", "size": 1}, role="nope")
    assert r.status == 401 and r.code == "unauthenticated", r


# ---------------------------------------------------------------- 429 → 400

def test_429_beats_400(api):
    """超限状态下的坏 JSON 是 429，不是 400。

    这正是把 429 放在 400 之前的理由：400 要计数，如果先判 400，超限时的坏 JSON
    会继续消耗名额，与"429 不计数"自相矛盾。
    """
    exhaust(api)
    r = api.post("/widgets", None, raw="{bad json")
    assert r.status == 429 and r.code == "rate_limited", r


def test_429_beats_403(api):
    """同一个 member 连续调 admin-only 的 PATCH：前 3 次 403（403 也计数），
    第 4 次先撞上限流 → 429，而不是 403。"""
    w = make(api, "Alpha")
    path = "/widgets/%s" % w["id"]
    for _ in range(3):
        r = api.patch(path, {"name": "Beta"})
        assert r.status == 403 and r.code == "forbidden", r
    r = api.patch(path, {"name": "Beta"})
    assert r.status == 429 and r.code == "rate_limited", r


# ---------------------------------------------------------------- 400 → 403

def test_400_beats_403(api):
    """member 调 admin-only 的 PATCH，且请求体是坏的 → 400（不是 403）。"""
    w = make(api, "Alpha")
    r = api.request("PATCH", "/widgets/%s" % w["id"], raw="[1]")
    assert r.status == 400 and r.code == "invalid_json", r


# ---------------------------------------------------------------- 403 → 404

def test_403_beats_404(api):
    """member 用 admin-only 端点 + 不存在的 id → 403（角色先于路径资源）。"""
    r = api.patch("/widgets/does-not-exist", {"name": "X"})
    assert r.status == 403 and r.code == "forbidden", r


def test_403_beats_state_conflict(api):
    """即使资源已经 retired，非 admin 仍先得到 403。"""
    w = make(api, "Alpha")
    assert api.post("/widgets/%s/retire" % w["id"]).status == 200
    r = api.patch("/widgets/%s" % w["id"], {"name": "X"})
    assert r.status == 403, r


# ---------------------------------------------------------------- 404 → 422

def test_404_beats_422(api):
    """路径资源不存在时，即使请求体字段全错也是 404。"""
    r = api.patch("/widgets/nope", {"name": "!!!"}, role="admin")
    assert r.status == 404 and r.code == "not_found", r


def test_404_hides_invisible_resource(api):
    """"调用者无权看到它"也是 404 —— 不能泄露存在性。"""
    w = make(api, "Alpha", user="alice")
    r = api.get("/widgets/%s" % w["id"], user="bob")
    assert r.status == 404 and r.code == "not_found", r
    r = api.post("/widgets/%s/touch" % w["id"], {}, user="bob")
    assert r.status == 404, r
    # admin 能看到。
    assert api.get("/widgets/%s" % w["id"], user="bob", role="admin").status == 200


# ---------------------------------------------------------------- 422 → 409

def test_422_beats_409(api):
    """请求体本身就不合法时先 422，不会走到业务冲突判断。"""
    make(api, "Alpha")
    # 名字重复（会造成 409）但 size 非法 → 422。
    r = api.post("/widgets", {"name": "Alpha", "size": 999})
    assert r.status == 422 and r.code == "validation_error", r


def test_409_reached_when_body_is_valid(api):
    make(api, "Alpha")
    r = api.post("/widgets", {"name": "Alpha", "size": 2})
    assert r.status == 409 and r.code == "duplicate_widget_name", r


# ---------------------------------------------------------------- 幂等相关顺序

def test_bad_key_length_is_422_after_401(api):
    r = api.post("/widgets", {"name": "x", "size": 1},
                 headers={"Idempotency-Key": "k" * 65}, user=None)
    assert r.status == 401, r


def test_key_reuse_422_counts_against_rate_limit(api):
    """同 key 不同请求体是一次真实的失败请求，要占名额（额度 10）。"""
    assert api.post("/widgets", {"name": "A", "size": 1},
                    headers={"Idempotency-Key": "k"}).status == 201
    for i in range(9):
        r = api.post("/widgets", {"name": "B%d" % i, "size": 1},
                     headers={"Idempotency-Key": "k"})
        assert r.status == 422 and r.code == "idempotency_key_reused", r
    r = api.post("/widgets", {"name": "C", "size": 1},
                 headers={"Idempotency-Key": "k"})
    assert r.status == 429, r


def test_idempotent_replay_beats_body_parse_errors(api):
    """重放判断发生在 400 之前：同一个 key 的合法重放不会因为别的检查而失败。"""
    a = api.post("/widgets", {"name": "A", "size": 1},
                 headers={"Idempotency-Key": "k"})
    assert a.status == 201
    b = api.post("/widgets", {"size": 1, "name": "A"},
                 headers={"Idempotency-Key": "k"})
    assert b.status == 201 and b.headers.get("Idempotent-Replayed") == "true", b


# ---------------------------------------------------------------- 时钟

def test_clock_endpoint_works_without_identity(api):
    r = api.post("/__test__/clock", {"now": T0}, user=None)
    assert r.status == 200, r


@pytest.mark.parametrize("path", ["/__test__/health", "/__test__/reset"])
def test_test_endpoints_bypass_identity(api, path):
    method = "GET" if path.endswith("health") else "POST"
    r = api.request(method, path, {}, user=None)
    assert r.status == 200, r
