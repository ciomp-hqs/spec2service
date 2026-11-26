"""黑盒 HTTP 客户端（stdlib + pytest only）。

这是 runtime 自测专用的一份**独立拷贝**：风格参考题目 ``conformance/harness.py``，
但刻意不 import ``given/`` 下的任何东西 —— 骨架的自测不能依赖题目材料，否则换
一份规格、或者题目材料不在手边时自测就跑不起来了。
"""

import json
import urllib.error
import urllib.request

# 绕开 shell 里的 http_proxy：被测服务永远是本机的。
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

    @property
    def error(self):
        j = self.json
        if isinstance(j, dict) and isinstance(j.get("error"), dict):
            return j["error"]
        return {}

    def __repr__(self):
        return "<Resp %s %s>" % (self.status, self.text[:400])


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
            data = raw.encode() if isinstance(raw, str) else raw
        elif body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=h)
        try:
            with _OPENER.open(req, timeout=15) as r:
                return Resp(r.status, r.headers, r.read().decode())
        except urllib.error.HTTPError as e:
            return Resp(e.code, e.headers, e.read().decode())

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body, **kw)

    def patch(self, path, body=None, **kw):
        return self.request("PATCH", path, body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def reset(self):
        r = self.request("POST", "/__test__/reset", {}, user=None)
        assert r.status == 200, "reset failed: %r" % (r,)

    def clock(self, iso):
        r = self.request("POST", "/__test__/clock", {"now": iso}, user=None)
        assert r.status == 200, "set clock failed: %r" % (r,)
        return r


def pages(api, path, *, limit, **kw):
    """翻完所有页；返回每页的 items 列表。"""
    out, cursor = [], None
    sep = "&" if "?" in path else "?"
    for _ in range(1000):
        q = "%s%slimit=%d" % (path, sep, limit) + ("&cursor=%s" % cursor if cursor else "")
        r = api.get(q, **kw)
        assert r.status == 200, r
        out.append(r.json["items"])
        cursor = r.json["next_cursor"]
        if cursor is None:
            return out
    raise AssertionError("pagination did not terminate")
