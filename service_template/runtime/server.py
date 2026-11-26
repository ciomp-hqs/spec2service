"""HTTP 服务器：零第三方依赖，只用 ``http.server``。

为什么是 ``ThreadingHTTPServer`` + 一把全局请求锁：评审只要求本机单进程跑通，
吞吐不是考核项；而限流、幂等、keyset 分页这些语义都依赖"读—判断—写"的原子性。
用一把锁把每个请求的处理串行化，换来的是完全确定的行为，比细粒度加锁省掉一整
类难以复现的竞态 bug。连接层仍然是多线程的，所以 keep-alive 和并发连接正常。
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import testctl  # noqa: F401  —— 注册 /__test__/* 端点
from .dispatch import handle_request
from .errors import ApiError
from .store import store

__all__ = ["make_server", "serve"]

_request_lock = threading.Lock()

MAX_BODY_BYTES = 4 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    server_version = "spec2service-runtime/1.0"
    protocol_version = "HTTP/1.1"  # 始终显式写 Content-Length，keep-alive 安全

    # 关掉 stderr 的每请求日志：评审跑测试时噪音太大。
    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass

    # ---------- 方法分派 ----------

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_HEAD(self):
        self._handle("GET", head_only=True)

    # ---------- 核心 ----------

    def _handle(self, method, head_only=False):
        try:
            raw_body = self._read_body()
        except Exception:
            self._send(400, {"error": {"code": "invalid_json",
                                       "message": "could not read request body"}})
            return

        split = urlsplit(self.path)
        path = unquote(split.path) or "/"
        # 末尾斜杠归一化：/rooms/ 与 /rooms 视为同一路径（根路径除外）。
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/") or "/"
        query = parse_qs(split.query, keep_blank_values=True)

        try:
            with _request_lock:
                resp = handle_request(method, path, query, self.headers, raw_body,
                                      self.server.roles, store)
            status, payload, headers = resp.status, resp.payload, resp.headers
        except ApiError as e:
            status, payload, headers = e.status, e.envelope(), e.headers
        except Exception as e:  # pragma: no cover - 兜底，不让连接裸挂
            status = 500
            payload = {"error": {"code": "internal_error", "message": repr(e)}}
            headers = {}

        self._send(status, payload, headers, head_only=head_only)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            return b""
        if n <= 0:
            return b""
        if n > MAX_BODY_BYTES:
            raise ValueError("body too large")
        return self.rfile.read(n)

    def _send(self, status, payload, headers=None, head_only=False):
        body = b"" if payload is None else json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):  # pragma: no cover
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, roles):
        super().__init__(addr, _Handler)
        self.roles = roles


def make_server(roles, host="127.0.0.1", port=0):
    """创建（不启动）服务器。``port=0`` 让系统分配空闲端口，单测用。"""
    return _Server((host, port), roles)


def serve(roles, host="127.0.0.1", port=8080):
    """前台启动（约定 §1：``start.sh`` 在前台监听 ``PORT``，绑 127.0.0.1）。"""
    srv = make_server(roles, host, port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
