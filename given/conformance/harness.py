"""Black-box HTTP harness shared by all conformance suites (stdlib + pytest only)."""
import json
import os
import urllib.error
import urllib.request

import pytest

# Bypass any shell http_proxy: the service under test is always local.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Resp:
    def __init__(self, status, headers, text):
        self.status = status
        self.headers = headers
        self.text = text
        try:
            self.json = json.loads(text) if text else None
        except ValueError:
            self.json = None

    @property
    def code(self):
        j = self.json
        if isinstance(j, dict) and isinstance(j.get("error"), dict):
            return j["error"].get("code")
        return None

    def __repr__(self):
        return f"<Resp {self.status} {self.text[:400]}>"


class Client:
    def __init__(self, base_url):
        self.base = base_url.rstrip("/")

    def request(self, method, path, body=None, *, user="alice", role=None,
                headers=None, raw=None):
        h = {"Accept": "application/json"}
        if user is not None:
            h["X-User-Id"] = user
        if role is not None:
            h["X-Role"] = role
        data = None
        if raw is not None:
            data = raw.encode()
        elif body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with _OPENER.open(req, timeout=15) as r:
                return Resp(r.status, r.headers, r.read().decode())
        except urllib.error.HTTPError as e:
            return Resp(e.code, e.headers, e.read().decode())

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body, **kw)

    def reset(self):
        r = self.request("POST", "/__test__/reset", {}, user=None)
        assert r.status == 200, f"reset failed: {r}"

    def clock(self, iso):
        r = self.request("POST", "/__test__/clock", {"now": iso}, user=None)
        assert r.status == 200, f"set clock failed: {r}"
        return r


def pytest_addoption(parser):
    parser.addoption("--base-url", default=os.environ.get("BASE_URL", "http://127.0.0.1:8080"),
                     help="service under test")


@pytest.fixture
def api(request):
    c = Client(request.config.getoption("--base-url"))
    c.reset()
    return c


def pages(api, path, *, limit, **kw):
    """Walk every page; returns list of pages (each a list of items)."""
    out, cursor = [], None
    sep = "&" if "?" in path else "?"
    for _ in range(1000):
        q = f"{path}{sep}limit={limit}" + (f"&cursor={cursor}" if cursor else "")
        r = api.get(q, **kw)
        assert r.status == 200, r
        out.append(r.json["items"])
        cursor = r.json["next_cursor"]
        if cursor is None:
            return out
    raise AssertionError("pagination did not terminate")
