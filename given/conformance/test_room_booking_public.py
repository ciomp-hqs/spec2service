"""Public conformance tests for specs/room-booking.md.

These are a SUBSET of what we run during review. Passing all of them is necessary, not sufficient.
"""
from harness import pages

T0 = "2030-01-01T00:00:00Z"


def make_room(api, name="Alpha", capacity=8):
    r = api.post("/rooms", {"name": name, "capacity": capacity}, user="root", role="admin")
    assert r.status == 201, r
    return r.json


def book(api, room_id, start, end, attendees=2, **kw):
    return api.post("/bookings", {"room_id": room_id, "start": start, "end": end,
                                  "attendees": attendees}, **kw)


def test_health(api):
    assert api.get("/__test__/health", user=None).status == 200


def test_missing_user_is_401(api):
    r = api.get("/rooms", user=None)
    assert r.status == 401 and r.code == "unauthenticated", r


def test_create_room_requires_admin(api):
    r = api.post("/rooms", {"name": "Alpha", "capacity": 8})
    assert r.status == 403 and r.code == "forbidden", r
    room = make_room(api)
    assert room["name"] == "Alpha" and room["capacity"] == 8 and isinstance(room["id"], str)


def test_room_validation(api):
    for cap in (0, 501, "8", 2.5):
        r = api.post("/rooms", {"name": "X", "capacity": cap}, role="admin")
        assert r.status == 422 and r.code == "validation_error", (cap, r)
    r = api.post("/rooms", {"name": "   ", "capacity": 4}, role="admin")
    assert r.status == 422, r


def test_list_rooms_sorted_by_name(api):
    for n in ("charlie", "Alpha", "bravo"):
        make_room(api, n)
    names = [r["name"] for r in api.get("/rooms").json["items"]]
    assert names == ["Alpha", "bravo", "charlie"]


def test_create_booking(api):
    api.clock(T0)
    room = make_room(api)
    r = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z", attendees=4)
    assert r.status == 201, r
    b = r.json
    assert b["room_id"] == room["id"] and b["user_id"] == "alice"
    assert b["start"] == "2030-01-01T10:00:00Z" and b["end"] == "2030-01-01T11:00:00Z"
    assert b["attendees"] == 4 and b["status"] == "confirmed" and b["created_at"] == T0


def test_booking_must_be_quarter_aligned(api):
    api.clock(T0)
    room = make_room(api)
    r = book(api, room["id"], "2030-01-01T10:10:00Z", "2030-01-01T11:00:00Z")
    assert r.status == 422 and r.code == "validation_error", r


def test_end_must_follow_start_and_max_4h(api):
    api.clock(T0)
    room = make_room(api)
    assert book(api, room["id"], "2030-01-01T11:00:00Z", "2030-01-01T10:00:00Z").status == 422
    assert book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T15:00:00Z").status == 422


def test_start_in_past_rejected(api):
    api.clock(T0)
    room = make_room(api)
    r = book(api, room["id"], "2029-12-31T10:00:00Z", "2029-12-31T11:00:00Z")
    assert r.status == 422, r


def test_attendees_over_capacity(api):
    api.clock(T0)
    room = make_room(api, capacity=4)
    r = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z", attendees=5)
    assert r.status == 422, r


def test_overlap_conflict(api):
    api.clock(T0)
    room = make_room(api)
    first = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z").json
    r = book(api, room["id"], "2030-01-01T10:30:00Z", "2030-01-01T11:30:00Z", user="bob")
    assert r.status == 409 and r.code == "booking_conflict", r
    assert r.json["error"]["conflicting_booking_id"] == first["id"]


def test_get_own_booking(api):
    api.clock(T0)
    room = make_room(api)
    b = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z").json
    r = api.get(f"/bookings/{b['id']}")
    assert r.status == 200 and r.json == b


def test_cancel_before_start(api):
    api.clock(T0)
    room = make_room(api)
    b = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z").json
    r = api.post(f"/bookings/{b['id']}/cancel", {})
    assert r.status == 200 and r.json["status"] == "cancelled", r


def test_list_pagination(api):
    api.clock(T0)
    room = make_room(api)
    for h in (12, 10, 11):
        assert book(api, room["id"], f"2030-01-01T{h}:00:00Z", f"2030-01-01T{h}:30:00Z").status == 201
    got = pages(api, "/bookings", limit=2)
    assert [len(p) for p in got] == [2, 1]
    assert [b["start"][11:13] for p in got for b in p] == ["10", "11", "12"]


def test_idempotent_replay(api):
    api.clock(T0)
    room = make_room(api)
    hdr = {"Idempotency-Key": "k-1"}
    a = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z", headers=hdr)
    b = book(api, room["id"], "2030-01-01T10:00:00Z", "2030-01-01T11:00:00Z", headers=hdr)
    assert a.status == 201 and b.status == 201, (a, b)
    assert a.json == b.json
    assert b.headers.get("Idempotent-Replayed") == "true"
    assert len(api.get("/bookings").json["items"]) == 1


def test_invalid_json_is_400(api):
    r = api.request("POST", "/bookings", raw="{not json")
    assert r.status == 400 and r.code == "invalid_json", r


def test_rate_limit(api):
    api.clock(T0)
    for _ in range(10):
        assert api.post("/bookings", {}).status == 422  # invalid, but still counted
    r = api.post("/bookings", {})
    assert r.status == 429 and r.code == "rate_limited", r
    assert int(r.headers["Retry-After"]) >= 1
