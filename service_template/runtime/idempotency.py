"""幂等记录（CONVENTIONS.md §8）。

* 作用域 ``(用户, 方法, 路径, key)``。路径是**请求的实际路径**（含 id），不含
  query string。不同用户用同一个 key 互不影响。
* **只记录 2xx**。非 2xx 不记录，同 key 重试会重新执行。
* 重放判定按 **JSON 语义** 比较请求体：键序无关。实现上存一份
  ``json.dumps(body, sort_keys=True)`` 的规范化串做比较键。
* 记录在服务生命周期内一直有效，``/__test__/reset`` 清空。
"""

import json
import threading

__all__ = ["IdempotencyStore", "idempotency", "canonical_body"]


def canonical_body(body):
    """请求体的规范化串：键序无关，用于"请求体是否相同"的判定。

    注意 ``1`` 与 ``1.0`` 在这里是不同的 —— JSON 层面它们是不同的字面量，
    保持区分比猜测"数值相等"更不容易出错。
    """
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class _Record:
    __slots__ = ("body_key", "status", "payload")

    def __init__(self, body_key, status, payload):
        self.body_key = body_key
        self.status = status
        self.payload = payload


class IdempotencyStore:
    def __init__(self):
        self._recs = {}
        self._lock = threading.Lock()

    @staticmethod
    def _scope(user_id, method, path, key):
        return (user_id, method, path, key)

    def lookup(self, user_id, method, path, key):
        with self._lock:
            return self._recs.get(self._scope(user_id, method, path, key))

    def record(self, user_id, method, path, key, body, status, payload):
        """只在 2xx 时记录。``payload`` 存的是首次响应体（深拷贝自序列化前的对象）。"""
        if not (200 <= status < 300):
            return
        with self._lock:
            self._recs[self._scope(user_id, method, path, key)] = _Record(
                canonical_body(body), status, json.loads(canonical_body(payload)),
            )

    def reset(self):
        with self._lock:
            self._recs.clear()


idempotency = IdempotencyStore()
