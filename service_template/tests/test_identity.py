"""CONVENTIONS.md §3 身份。"""


def test_user_id_present_is_ok(api):
    assert api.get("/widgets", user="alice").status == 200


def test_missing_user_id_is_401(api):
    r = api.get("/widgets", user=None)
    assert r.status == 401 and r.code == "unauthenticated", r


def test_empty_user_id_is_401(api):
    r = api.get("/widgets", user="")
    assert r.status == 401 and r.code == "unauthenticated", r


def test_user_id_64_chars_is_ok(api):
    assert api.get("/widgets", user="u" * 64).status == 200


def test_user_id_65_chars_is_401(api):
    r = api.get("/widgets", user="u" * 65)
    assert r.status == 401 and r.code == "unauthenticated", r


def test_role_absent_uses_default_role(api):
    """默认角色是 member：member 不能 PATCH（admin only）→ 403，说明默认生效了。"""
    w = api.post("/widgets", {"name": "Alpha", "size": 1}).json
    r = api.patch("/widgets/%s" % w["id"], {"name": "Beta"})
    assert r.status == 403 and r.code == "forbidden", r


def test_valid_role_is_accepted(api):
    w = api.post("/widgets", {"name": "Alpha", "size": 1}).json
    r = api.patch("/widgets/%s" % w["id"], {"name": "Beta"}, role="admin")
    assert r.status == 200 and r.json["name"] == "Beta", r


def test_unknown_role_is_401_not_403(api):
    """取值不在规格定义内 → 401（而不是 403），这是最容易写错的一条。"""
    r = api.get("/widgets", role="superuser")
    assert r.status == 401 and r.code == "unauthenticated", r


def test_empty_role_header_is_401(api):
    r = api.get("/widgets", role="")
    assert r.status == 401 and r.code == "unauthenticated", r


def test_role_is_case_sensitive(api):
    r = api.get("/widgets", role="Admin")
    assert r.status == 401 and r.code == "unauthenticated", r


def test_test_endpoints_need_no_identity(api):
    assert api.get("/__test__/health", user=None).status == 200
    assert api.post("/__test__/reset", {}, user=None).status == 200
    assert api.post("/__test__/clock", {"now": "2030-01-01T00:00:00Z"},
                    user=None).status == 200


def test_test_endpoints_ignore_bogus_role(api):
    """``/__test__/*`` 不做身份校验，所以连非法角色也不该让它 401。"""
    r = api.post("/__test__/reset", {}, user=None, role="not-a-role")
    assert r.status == 200, r
