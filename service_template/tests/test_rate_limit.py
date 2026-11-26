"""限流原语。示例规格里的语义（这里作为通用原语被固化下来）：

* per-(用户, 桶) 滑动窗口，``limit`` 次 / ``window_s`` 秒；
* 时刻 ``t`` 的请求在 ``now < t + window_s`` 期间占一个名额；
* 超限 → ``429 rate_limited`` + ``Retry-After``（等到最早名额释放的秒数，向上取整，
  最小 1）；
* 计数的请求：通过身份校验的一切请求，**包括随后 400/409/422 失败的**；
* 不计数：401、429、幂等重放。

范例 app 里的 ``POST /widgets`` 是 10 次 / 60 秒。
"""

import pytest

T0 = "2030-01-01T00:00:00Z"


def body(name="Alpha", size=3):
    return {"name": name, "size": size}


def create(api, b=None, **kw):
    return api.post("/widgets", b if b is not None else body(), **kw)


LIMIT = 10
WINDOW = 60


def exhaust(api, n=LIMIT, **kw):
    for i in range(n):
        r = create(api, body("w%d" % i), **kw)
        assert r.status in (201, 409), r


# ---------------------------------------------------------------- 基本语义

def test_under_limit_is_allowed(api):
    for i in range(LIMIT):
        assert create(api, body("w%d" % i)).status == 201


def test_over_limit_is_429(api):
    exhaust(api)
    r = create(api, body("extra"))
    assert r.status == 429 and r.code == "rate_limited", r


def test_429_message_shape(api):
    exhaust(api)
    r = create(api, body("extra"))
    assert r.status == 429
    assert set(r.json) == {"error"}
    assert r.json["error"]["code"] == "rate_limited"
    assert isinstance(r.json["error"]["message"], str)


# ---------------------------------------------------------------- Retry-After

def test_retry_after_is_present_and_at_least_1(api):
    api.clock(T0)
    exhaust(api)
    r = create(api, body("extra"))
    assert r.status == 429
    assert "Retry-After" in r.headers
    assert int(r.headers["Retry-After"]) >= 1


def test_retry_after_counts_down_as_clock_advances(api):
    """冻结时钟下的精确值：5 次都在 t0 占用，最早一 个在 t0+60 释放。

    t0       → 第 6 次 429，等 60s
    t0+1     → 等 59s
    t0+30    → 等 30s
    t0+59.5  → 等 0.5s → 向上取整 1
    t0+60    → 名额全部释放，放行
    """
    api.clock(T0)
    exhaust(api)
    cases = [
        ("2030-01-01T00:00:00Z", 60),
        ("2030-01-01T00:00:01Z", 59),
        ("2030-01-01T00:00:30Z", 30),
        ("2030-01-01T00:00:59Z", 1),
        ("2030-01-01T00:00:59.5Z", 1),   # 0.5 → ceil 1
        ("2030-01-01T00:00:59.001Z", 1),  # 0.999 → ceil 1
    ]
    for when, expected in cases:
        api.clock(when)
        r = create(api, body("extra"))
        assert r.status == 429, (when, r)
        assert int(r.headers["Retry-After"]) == expected, (when, r.headers["Retry-After"])


def test_window_slides_and_frees_a_slot(api):
    api.clock(T0)
    exhaust(api)
    assert create(api, body("x")).status == 429
    api.clock("2030-01-01T00:01:00Z")   # t0 + 60：十个名额同时释放
    for i in range(LIMIT):
        assert create(api, body("after-%d" % i)).status == 201
    # 又满了。
    assert create(api, body("y")).status == 429


def test_retry_after_tracks_earliest_slot_not_latest(api):
    """名额逐个释放，Retry-After 只看**最早**那个。"""
    api.clock(T0)
    create(api, body("a"))                       # t0
    api.clock("2030-01-01T00:00:10Z")
    for i in range(LIMIT - 1):                   # t0+10 用掉其余名额
        assert create(api, body("b%d" % i)).status == 201
    api.clock("2030-01-01T00:00:20Z")
    r = create(api, body("c"))
    assert r.status == 429, r
    # 最早的名额在 t0+60 = t+40 释放。
    assert int(r.headers["Retry-After"]) == 40, r.headers["Retry-After"]


def test_retry_after_reported_even_when_window_is_lamost_over(api):
    api.clock(T0)
    exhaust(api)
    api.clock("2030-01-01T00:00:59.999Z")
    r = create(api, body("x"))
    assert r.status == 429
    assert int(r.headers["Retry-After"]) == 1


# ---------------------------------------------------------------- 计数范围

def test_failed_requests_still_count(api):
    """422 计入限流：规格明确要求"包括随后因 400/409/422 失败的请求"。"""
    for _ in range(LIMIT):
        assert create(api, {}).status == 422
    r = create(api, body("ok"))
    assert r.status == 429 and r.code == "rate_limited", r


def test_409_failures_still_count(api):
    assert create(api, body("Alpha")).status == 201
    for _ in range(LIMIT - 1):
        assert create(api, body("Alpha")).status == 409
    r = create(api, body("Bravo"))
    assert r.status == 429, r


def test_400_failures_still_count(api):
    for _ in range(LIMIT):
        r = api.post("/widgets", None, raw="{bad")
        assert r.status == 400, r
    r = api.post("/widgets", None, raw="{bad")
    assert r.status == 429, r


def test_401_does_not_count(api):
    for _ in range(20):
        r = api.get("/widgets", user=None)
        assert r.status == 401
    # 身份校验失败完全没占用名额。
    for i in range(LIMIT):
        assert create(api, body("w%d" % i)).status == 201


def test_429_itself_does_not_count(api):
    exhaust(api)
    for _ in range(20):
        assert create(api, body("x")).status == 429
    api.clock("2030-01-01T00:01:00Z")
    # 如果 429 也计数，这里仍然会 429。
    for i in range(LIMIT):
        assert create(api, body("after-%d" % i)).status == 201


def test_idempotent_replay_does_not_count(api):
    """幂等重放不计入限流：5 次额度用完，第 6 次是同 key 重放 → 仍是 201 而不是 429。"""
    a = create(api, body("Alpha"), headers={"Idempotency-Key": "k"})
    assert a.status == 201
    for i in range(LIMIT - 1):
        assert create(api, body("w%d" % i)).status == 201
    r = create(api, body("Alpha"), headers={"Idempotency-Key": "k"})
    assert r.status == 201 and r.headers.get("Idempotent-Replayed") == "true", r
    # 额度确实已经满了。
    assert create(api, body("extra")).status == 429


# ---------------------------------------------------------------- 作用域

def test_limit_is_per_user(api):
    exhaust(api, user="alice")
    assert create(api, body("x"), user="alice").status == 429
    assert create(api, body("y"), user="bob").status == 201


def test_limit_is_per_bucket(api):
    """不同桶互不影响（范例里 inspect 是独立桶）。"""
    exhaust(api)
    assert create(api, body("x")).status == 429
    w = api.get("/widgets?limit=100").json["items"][0]
    # inspect 端点有自己的桶，不受 create 用尽的影响。
    assert api.post("/widgets/%s/inspect" % w["id"]).status == 200


def test_named_bucket_is_shared_between_endpoints(api):
    w = create(api, body("Alpha")).json
    for _ in range(2):
        assert api.post("/widgets/%s/inspect" % w["id"]).status == 200
    r = api.post("/widgets/%s/inspect" % w["id"])
    assert r.status == 429 and int(r.headers["Retry-After"]) >= 1, r


# ---------------------------------------------------------------- reset

def test_reset_clears_counters(api):
    exhaust(api)
    assert create(api, body("x")).status == 429
    api.reset()
    for i in range(LIMIT):
        assert create(api, body("w%d" % i)).status == 201
