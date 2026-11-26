"""CONVENTIONS.md §8 幂等。"""

T0 = "2030-01-01T00:00:00Z"


def body(name="Alpha", size=3):
    return {"name": name, "size": size}


def create(api, b=None, key=None, **kw):
    headers = {"Idempotency-Key": key} if key is not None else None
    return api.post("/widgets", b if b is not None else body(), headers=headers, **kw)


def count(api, **kw):
    return len(api.get("/widgets?limit=100", **kw).json["items"])


# ---------------------------------------------------------------- key 校验

def test_key_of_length_1_is_accepted(api):
    assert create(api, key="k").status == 201


def test_key_of_length_64_is_accepted(api):
    assert create(api, key="k" * 64).status == 201


def test_key_of_length_65_is_422(api):
    r = create(api, key="k" * 65)
    assert r.status == 422 and r.code == "validation_error", r


def test_empty_key_is_422(api):
    r = create(api, key="")
    assert r.status == 422 and r.code == "validation_error", r
    assert count(api) == 0, "a rejected request must not create anything"


def test_no_key_means_no_idempotency(api):
    """不带 key 的两次相同请求是两次独立请求（第二次撞业务冲突）。"""
    assert create(api).status == 201
    r = create(api)
    assert r.status == 409 and r.code == "duplicate_widget_name", r


# ---------------------------------------------------------------- 重放

def test_replay_returns_first_status_and_body(api):
    api.clock(T0)
    a = create(api, key="k-1")
    b = create(api, key="k-1")
    assert a.status == 201 and b.status == 201, (a, b)
    assert a.json == b.json


def test_replay_sets_response_header(api):
    a = create(api, key="k-1")
    b = create(api, key="k-1")
    assert a.headers.get("Idempotent-Replayed") is None, a.headers
    assert b.headers.get("Idempotent-Replayed") == "true", b.headers


def test_replay_has_no_side_effects(api):
    for _ in range(5):
        assert create(api, key="k-1").status == 201
    assert count(api) == 1, "replays must not create extra rows"


def test_replay_ignores_key_order_in_body(api):
    """请求体按 **JSON 语义** 比较：键序无关。"""
    a = api.post("/widgets", None, headers={"Idempotency-Key": "k"},
                 raw='{"name":"Alpha","size":3}')
    b = api.post("/widgets", None, headers={"Idempotency-Key": "k"},
                 raw='{"size":3,"name":"Alpha"}')
    assert a.status == 201 and b.status == 201, (a, b)
    assert b.headers.get("Idempotent-Replayed") == "true", b.headers
    assert count(api) == 1


def test_replay_treats_whitespace_as_insignificant(api):
    a = api.post("/widgets", None, headers={"Idempotency-Key": "k"},
                 raw='{"name":"Alpha","size":3}')
    b = api.post("/widgets", None, headers={"Idempotency-Key": "k"},
                 raw='{\n  "name" : "Alpha" ,\n  "size" : 3\n}')
    assert a.status == 201 and b.status == 201, (a, b)
    assert b.headers.get("Idempotent-Replayed") == "true", b.headers


# ---------------------------------------------------------------- 不同请求体

def test_same_key_different_body_is_422_idempotency_key_reused(api):
    assert create(api, body("Alpha"), key="k").status == 201
    r = create(api, body("Bravo"), key="k")
    assert r.status == 422 and r.code == "idempotency_key_reused", r
    assert count(api) == 1, "the rejected retry must not create anything"


def test_reuse_rejection_does_not_overwrite_the_record(api):
    assert create(api, body("Alpha"), key="k").status == 201
    assert create(api, body("Bravo"), key="k").status == 422
    # 原来的记录还在，原请求体仍然能正常重放。
    r = create(api, body("Alpha"), key="k")
    assert r.status == 201 and r.headers.get("Idempotent-Replayed") == "true", r


# ---------------------------------------------------------------- 只记录 2xx

def test_non_2xx_is_not_recorded_422(api):
    """422 不记录：同一个 key 重试时会重新执行，所以修正请求体后能成功。"""
    r = create(api, body("   "), key="k")   # name 去空白后为空 → 422
    assert r.status == 422 and r.code == "validation_error", r
    r = create(api, body("Alpha"), key="k")
    assert r.status == 201, r
    assert r.headers.get("Idempotent-Replayed") is None, r.headers


def test_non_2xx_is_not_recorded_409(api):
    assert create(api, body("Alpha")).status == 201          # 占掉名字
    r = create(api, body("Alpha"), key="k")
    assert r.status == 409, r
    # 409 没被记录：换个请求体用同一个 key 不该是 idempotency_key_reused。
    r = create(api, body("Bravo"), key="k")
    assert r.status == 201, r


def test_non_2xx_is_not_recorded_400(api):
    r = api.post("/widgets", None, headers={"Idempotency-Key": "k"}, raw="{bad")
    assert r.status == 400 and r.code == "invalid_json", r
    r = create(api, body("Alpha"), key="k")
    assert r.status == 201, r


def test_non_2xx_is_not_recorded_403(api):
    """403 不记录：换成 admin 用同一个 key 重试时会重新执行并成功。"""
    w = create(api, body("Alpha")).json
    path = "/widgets/%s" % w["id"]
    h = {"Idempotency-Key": "k"}
    r = api.patch(path, {"name": "Bravo"}, headers=h)
    assert r.status == 403 and r.code == "forbidden", r
    r = api.patch(path, {"name": "Bravo"}, headers=h, role="admin")
    assert r.status == 200 and r.json["name"] == "Bravo", r
    assert r.headers.get("Idempotent-Replayed") is None, r.headers


# ---------------------------------------------------------------- 作用域

def test_scope_is_per_user(api):
    a = create(api, key="shared", user="alice")
    b = create(api, body("Bravo"), key="shared", user="bob")
    assert a.status == 201 and b.status == 201, (a, b)
    assert b.headers.get("Idempotent-Replayed") is None, b.headers
    assert count(api, user="root", role="admin") == 2


def test_scope_is_per_path(api):
    """同一个 key 用在不同路径上互不影响。"""
    w = create(api, body("Alpha"), key="k").json
    r = api.post("/widgets/%s/retire" % w["id"], {}, headers={"Idempotency-Key": "k"})
    # retire 端点没声明 idempotent，所以 key 被忽略，正常执行。
    assert r.status == 200 and r.json["status"] == "retired", r


def test_records_survive_until_reset(api):
    assert create(api, key="k").status == 201
    # 中间做些别的事情，记录不该过期。
    for i in range(5):
        api.get("/widgets")
    r = create(api, key="k")
    assert r.headers.get("Idempotent-Replayed") == "true", r.headers
    api.reset()
    r = create(api, key="k")
    assert r.status == 201 and r.headers.get("Idempotent-Replayed") is None, r.headers


def test_key_is_ignored_on_non_idempotent_endpoint(api):
    w = create(api, body("Alpha")).json
    h = {"Idempotency-Key": "k" * 200}  # 长度非法，但端点不支持幂等 → 不该报 422
    r = api.post("/widgets/%s/touch" % w["id"], {}, headers=h)
    assert r.status == 200, r
