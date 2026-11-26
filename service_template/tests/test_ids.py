"""CONVENTIONS.md §7 ID。"""


def make(api, name):
    r = api.post("/widgets", {"name": name, "size": 1})
    assert r.status == 201, r
    return r.json


def test_ids_are_opaque_strings(api):
    w = make(api, "Alpha")
    assert isinstance(w["id"], str) and w["id"]
    # 不透明：不该把业务字段编进 id。
    assert "Alpha" not in w["id"] and "alice" not in w["id"]


def test_ids_are_unique(api):
    ids = []
    for i in range(50):
        if i and i % 9 == 0:
            # 范例端点限流 10 次/60 秒：推进服务时钟让名额释放。
            api.clock("2030-01-01T%02d:00:00Z" % (i // 9))
        ids.append(make(api, "w%03d" % i)["id"])
    assert len(set(ids)) == 50


def test_ids_are_fixed_length_and_lexicographically_monotonic(api):
    """额外保证（约定只要求唯一）：码点升序 == 创建顺序。

    这让"按 id 升序"和"按创建顺序"等价，下游排序规则里的 id 兜底不会和直觉冲突。
    """
    ids = []
    for i in range(30):
        if i and i % 9 == 0:
            api.clock("2030-01-01T%02d:00:00Z" % (i // 9))
        ids.append(make(api, "w%03d" % i)["id"])
    assert len({len(i) for i in ids}) == 1, "ids must be fixed length"
    assert ids == sorted(ids), "ids must be increasing in codepoint order"


def test_ids_stay_monotonic_across_reset(api):
    first = make(api, "Alpha")["id"]
    api.reset()
    second = make(api, "Alpha")["id"]
    assert second > first, (first, second)


def test_ids_stay_monotonic_when_clock_is_frozen_in_the_past(api):
    """id 用真实时间而不是服务时钟：把时钟拨到 1971 也不能破坏单调性。"""
    first = make(api, "Alpha")["id"]
    api.clock("1971-01-01T00:00:00Z")
    second = make(api, "Bravo")["id"]
    assert second > first, (first, second)
