"""CONVENTIONS.md §9 分页。重点是 keyset 游标的稳定性。"""

from harness import pages


def make(api, name, **kw):
    r = api.post("/widgets", {"name": name, "size": 1}, **kw)
    assert r.status == 201, r
    return r.json


BATCH = 9  # 范例端点限流 10 次/60 秒，每批留 1 个余量


def seed(api, names):
    """批量造数据。示例端点有 10 次/60 秒的限流，所以每批 9 条就把服务时钟推进
    一分钟让名额释放 —— 限流是 per-user 的，这里保持同一个用户，方便断言过滤语义。
    """
    out = []
    for i, n in enumerate(names):
        if i and i % BATCH == 0:
            api.clock("2030-01-01T%02d:%02d:00Z" % (i // BATCH, 0))
        out.append(make(api, n))
    return out


def names_of(items):
    return [i["name"] for i in items]


# ---------------------------------------------------------------- limit

def test_default_limit_is_20(api):
    seed(api, ["w%03d" % i for i in range(25)])
    r = api.get("/widgets")
    assert r.status == 200
    assert len(r.json["items"]) == 20, r
    assert r.json["next_cursor"] is not None


def test_limit_boundaries_are_accepted(api):
    seed(api, ["w%03d" % i for i in range(3)])
    for limit in (1, 2, 100):
        r = api.get("/widgets?limit=%d" % limit)
        assert r.status == 200, (limit, r)


def test_invalid_limit_is_422(api):
    # %D9%A3 是 "٣"（Arabic-Indic digit 3）的百分号编码 —— str.isdigit() 对它返回
    # True，但约定说的"整数"是 ASCII 十进制，所以必须 422。
    for raw in ("0", "-1", "101", "abc", "2.5", "1e2", "", "%20", "0x10", "%D9%A3"):
        r = api.get("/widgets?limit=%s" % raw)
        assert r.status == 422 and r.code == "validation_error", (raw, r)


# ---------------------------------------------------------------- cursor

def test_unrecognized_cursor_is_422(api):
    seed(api, ["a", "b", "c"])
    for raw in ("abc", "!!!!", "Zm9v", "W10=", "e30=", "WyJhIl0=", "WzEsMl0="):
        r = api.get("/widgets?cursor=%s" % raw)
        assert r.status == 422 and r.code == "validation_error", (raw, r)


def test_cursor_from_previous_page_is_accepted(api):
    seed(api, ["a", "b", "c"])
    first = api.get("/widgets?limit=2")
    r = api.get("/widgets?limit=2&cursor=%s" % first.json["next_cursor"])
    assert r.status == 200 and names_of(r.json["items"]) == ["c"], r


def test_cursor_is_opaque(api):
    seed(api, ["alpha", "bravo", "charlie"])
    cursor = api.get("/widgets?limit=1").json["next_cursor"]
    assert isinstance(cursor, str)
    assert "alpha" not in cursor  # 不是明文


# ---------------------------------------------------------------- next_cursor

def test_next_cursor_is_null_only_when_exhausted(api):
    seed(api, ["a", "b", "c", "d"])
    got = pages(api, "/widgets", limit=2)
    assert [len(p) for p in got] == [2, 2]
    # 最后一页正好填满，但后面确实没有数据了 → null。
    assert api.get("/widgets?limit=4").json["next_cursor"] is None


def test_exact_multiple_page_size_terminates(api):
    seed(api, ["a", "b"])
    r1 = api.get("/widgets?limit=2")
    assert r1.json["next_cursor"] is None, r1


def test_empty_result_has_null_cursor(api):
    r = api.get("/widgets?limit=5")
    assert r.json == {"items": [], "next_cursor": None}, r


def test_walks_every_item_in_sorted_order(api):
    seed(api, ["delta", "Alpha", "charlie", "bravo"])
    got = pages(api, "/widgets", limit=1)
    flat = names_of([i for p in got for i in p])
    assert flat == ["Alpha", "bravo", "charlie", "delta"], flat


def test_filter_is_preserved_across_pages(api):
    seed(api, ["a", "b", "c", "d"])
    # member 只看自己的；bob 的不该出现在 alice 的翻页里。
    make(api, "zz", user="bob")
    flat = [i for p in pages(api, "/widgets", limit=2) for i in p]
    assert all(i["owner_id"] == "alice" for i in flat)
    assert len(flat) == 4


# ---------------------------------------------------------------- 稳定性

def test_insert_during_pagination_does_not_duplicate_or_skip(api):
    """翻页过程中插入：已返回的不重复，未变的不跳过。

    排序键是 name。先取第 1 页 ``[w000, w001]``，然后插入 ``w0005``（排序位置落在
    第 1 页**内部**，即已经翻过的区间里）和 ``w0025``（落在后面）。
    * ``w0005`` 不该出现 —— 否则第 1 页返回过的区间被重新遍历了（offset 游标的典型
      症状是整体右移导致重复）；
    * ``w002`` 之后的条目一个都不能少。
    """
    seed(api, ["w000", "w001", "w002", "w003", "w004"])
    p1 = api.get("/widgets?limit=2")
    assert names_of(p1.json["items"]) == ["w000", "w001"], p1
    cursor = p1.json["next_cursor"]

    make(api, "w0005")   # 落在 w000 与 w001 之间 —— 已翻过的区间
    make(api, "w0025")   # 落在 w002 与 w003 之间 —— 还没翻到的区间

    rest = []
    while cursor is not None:
        r = api.get("/widgets?limit=2&cursor=%s" % cursor)
        assert r.status == 200, r
        rest.extend(names_of(r.json["items"]))
        cursor = r.json["next_cursor"]

    assert "w0005" not in rest, rest           # 不重复遍历已返回区间
    assert rest == ["w002", "w0025", "w003", "w004"], rest  # 未变的没被跳过
    assert len(rest) == len(set(rest))


def test_delete_during_pagination_does_not_skip(api):
    """翻页过程中删除：未变的条目不能被跳过。

    offset 游标在这里会把删除位置之后的条目整体左移一格，导致恰好跳掉一条。
    """
    seed(api, ["w000", "w001", "w002", "w003", "w004", "w005"])
    rows = {w["name"]: w["id"] for w in api.get("/widgets?limit=100").json["items"]}

    p1 = api.get("/widgets?limit=2")
    assert names_of(p1.json["items"]) == ["w000", "w001"], p1
    cursor = p1.json["next_cursor"]

    # 删掉已翻过的一条 + 还没翻到的一条。
    assert api.delete("/widgets/%s" % rows["w000"], role="admin").status == 200
    assert api.delete("/widgets/%s" % rows["w003"], role="admin").status == 200

    rest = []
    while cursor is not None:
        r = api.get("/widgets?limit=2&cursor=%s" % cursor)
        assert r.status == 200, r
        rest.extend(names_of(r.json["items"]))
        cursor = r.json["next_cursor"]

    assert rest == ["w002", "w004", "w005"], rest
    assert len(rest) == len(set(rest))


def test_deleting_the_cursor_row_itself_is_handled(api):
    """游标指向的那一行被删掉之后，下一页仍然从正确的位置继续。

    这是 keyset 游标的关键好处：游标是一个**位置**，不是一个必须存在的行。
    """
    seed(api, ["w000", "w001", "w002", "w003"])
    rows = {w["name"]: w["id"] for w in api.get("/widgets?limit=100").json["items"]}
    p1 = api.get("/widgets?limit=2")
    cursor = p1.json["next_cursor"]
    assert api.delete("/widgets/%s" % rows["w001"], role="admin").status == 200

    r = api.get("/widgets?limit=10&cursor=%s" % cursor)
    assert names_of(r.json["items"]) == ["w002", "w003"], r
    assert r.json["next_cursor"] is None


def test_duplicate_sort_keys_are_broken_by_id(api):
    """同名（排序键相同）时按 id 升序兜底，所以翻页不会卡住或重复。"""
    seed(api, ["same-%d" % i for i in range(5)])
    # 制造排序键完全相同的一批：用 status 过滤不到的另一个字段无所谓，这里改用
    # 大小写不同但 key 相同的名字。
    api.reset()
    for n in ("dup", "DUP", "Dup", "dUp"):
        make(api, n)
    flat = [i for p in pages(api, "/widgets", limit=1) for i in p]
    assert len(flat) == 4
    ids = [i["id"] for i in flat]
    assert ids == sorted(ids), ids
