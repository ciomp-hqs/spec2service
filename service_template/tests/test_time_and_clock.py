"""CONVENTIONS.md §5 时间 / §6 服务时钟。"""

import re
import time

import pytest

T0 = "2030-01-01T00:00:00Z"
UTC_OUT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def make_widget(api, name="Alpha"):
    r = api.post("/widgets", {"name": name, "size": 1})
    assert r.status == 201, r
    return r.json


# ---------------------------------------------------------------- §5 输入解析

GOOD = [
    "2030-01-01T10:00:00Z",
    "2030-01-01T10:00:00z",
    "2030-01-01T10:00:00.5Z",
    "2030-01-01T10:00:00.123456Z",
    "2030-01-01T10:00:00.123456789Z",
    "2030-01-01T18:00:00+08:00",
    "2030-01-01T02:00:00-08:00",
    "2030-01-01T10:00:00+00:00",
]

BAD = [
    "2030-01-01T10:00:00",       # 没有时区
    "2030-01-01 10:00:00Z",      # 空格代替 T
    "2030-01-01T10:00Z",         # 缺秒
    "2030-01-01",                # 只有日期
    "2030-01-01T10:00:00+0800",  # 偏移没冒号
    "2030-01-01T10:00:00+8:00",  # 偏移位数不足
    "2030-13-01T10:00:00Z",      # 月份非法
    "2030-02-30T10:00:00Z",      # 日期不存在
    "2030-01-01T25:00:00Z",      # 小时非法
    "2030-01-01T10:60:00Z",      # 分钟非法
    "2030-01-01T10:00:00Z ",     # 尾部空格
    " 2030-01-01T10:00:00Z",     # 前导空格
    "",
    "not-a-time",
    "1767225600",                # epoch 秒
]


@pytest.mark.parametrize("value", GOOD)
def test_accepts_valid_instants(api, value):
    api.clock("2029-01-01T00:00:00Z")
    w = make_widget(api)
    r = api.post("/widgets/%s/schedule" % w["id"], {"at": value})
    assert r.status == 200, (value, r)


@pytest.mark.parametrize("value", BAD)
def test_rejects_invalid_instants_with_422(api, value):
    api.clock("2029-01-01T00:00:00Z")
    w = make_widget(api)
    r = api.post("/widgets/%s/schedule" % w["id"], {"at": value})
    assert r.status == 422 and r.code == "validation_error", (value, r)


@pytest.mark.parametrize("value", [None, 1767225600, [], {}, True])
def test_rejects_non_string_instants(api, value):
    api.clock("2029-01-01T00:00:00Z")
    w = make_widget(api)
    r = api.post("/widgets/%s/schedule" % w["id"], {"at": value})
    assert r.status == 422 and r.code == "validation_error", (value, r)


# ---------------------------------------------------------------- §5 输出格式

def test_output_is_utc_without_fractional_seconds(api):
    api.clock("2029-01-01T00:00:00Z")
    w = make_widget(api)
    r = api.post("/widgets/%s/schedule" % w["id"],
                 {"at": "2030-01-01T18:30:00.987654+08:00"})
    assert r.status == 200, r
    # 同一绝对时刻换算成 UTC，小数秒被截断。
    assert r.json["scheduled_at"] == "2030-01-01T10:30:00Z", r
    assert UTC_OUT.match(r.json["scheduled_at"])


def test_created_at_is_utc_shape(api):
    api.clock("2030-06-15T07:08:09Z")
    w = make_widget(api)
    assert w["created_at"] == "2030-06-15T07:08:09Z", w
    assert UTC_OUT.match(w["created_at"])


def test_comparison_is_by_absolute_instant(api):
    """``2030-01-01T09:00:00+08:00`` == ``2030-01-01T01:00:00Z``，早于时钟 → 422。"""
    api.clock("2030-01-01T02:00:00Z")
    w = make_widget(api)
    r = api.post("/widgets/%s/schedule" % w["id"], {"at": "2030-01-01T09:00:00+08:00"})
    assert r.status == 422, r
    # 同一时刻用另一种时区表达、但晚于时钟 → 通过。
    r = api.post("/widgets/%s/schedule" % w["id"], {"at": "2030-01-01T11:00:00+08:00"})
    assert r.status == 200 and r.json["scheduled_at"] == "2030-01-01T03:00:00Z", r


# ---------------------------------------------------------------- §6 服务时钟

def test_clock_sets_and_echoes_utc(api):
    r = api.post("/__test__/clock", {"now": "2030-01-01T18:00:00+08:00"}, user=None)
    assert r.status == 200 and r.json == {"now": "2030-01-01T10:00:00Z"}, r


def test_clock_rejects_invalid_instant(api):
    r = api.post("/__test__/clock", {"now": "2030-01-01T10:00:00"}, user=None)
    assert r.status == 422 and r.code == "validation_error", r
    r = api.post("/__test__/clock", {}, user=None)
    assert r.status == 422, r


def test_clock_is_frozen_after_being_set(api):
    api.clock(T0)
    w = make_widget(api)
    first = api.post("/widgets/%s/touch" % w["id"]).json["touched_at"]
    time.sleep(1.1)
    second = api.post("/widgets/%s/touch" % w["id"]).json["touched_at"]
    assert first == second == T0, (first, second)


def test_setting_clock_again_moves_it(api):
    api.clock(T0)
    w = make_widget(api)
    assert api.post("/widgets/%s/touch" % w["id"]).json["touched_at"] == T0
    api.clock("2031-07-01T12:00:00Z")
    assert api.post("/widgets/%s/touch" % w["id"]).json["touched_at"] == "2031-07-01T12:00:00Z"


def test_reset_restores_real_time(api):
    api.clock(T0)
    w = make_widget(api)
    assert api.post("/widgets/%s/touch" % w["id"]).json["touched_at"] == T0
    api.reset()
    w = make_widget(api)
    assert w["created_at"] != T0, w
    assert w["created_at"].startswith("20"), w


def test_reset_clears_data(api):
    make_widget(api, "Alpha")
    assert len(api.get("/widgets").json["items"]) == 1
    api.reset()
    assert api.get("/widgets").json["items"] == []
