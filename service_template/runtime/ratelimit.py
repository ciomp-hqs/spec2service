"""滑动窗口限流原语。

语义（示例规格里写得最细，但这是通用原语）：

* 作用域是 per-(用户, 桶)。桶由端点声明，默认用 "METHOD path-pattern"。
* 时刻 ``t`` 的请求，在 ``now < t + window`` 的这段时间内占用一个名额。
  所以剔除名额的条件是 ``ts + window <= now``（半开区间，和"左闭右开"一致）。
* 超限 → ``429 rate_limited``，``Retry-After`` = 等到窗口内**最早**一个名额释放
  所需的秒数，向上取整，最小 1。
* 哪些请求计数由 runtime 的检查顺序决定，不由这里决定：runtime 在 429 检查点
  consume 一个名额，于是"通过身份校验的请求都计数（含随后 400/409/422 失败的）、
  401/429/幂等重放不计数"自动成立。

时间一律由调用方传入服务时钟的 ``now``（``datetime``），所以 ``/__test__/clock``
冻结时钟时限流行为是确定的、可测的。
"""

import math
import threading

__all__ = ["RateLimit", "RateLimiter", "rate_limiter"]


class RateLimit:
    """端点上的限流声明。``bucket=None`` 表示用 "METHOD path-pattern" 做桶名。"""

    __slots__ = ("limit", "window_s", "bucket")

    def __init__(self, limit, window_s, bucket=None):
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive int")
        if not isinstance(window_s, (int, float)) or window_s <= 0:
            raise ValueError("window_s must be positive")
        self.limit = limit
        self.window_s = float(window_s)
        self.bucket = bucket

    def __repr__(self):
        return "RateLimit(limit=%d, window_s=%g, bucket=%r)" % (
            self.limit, self.window_s, self.bucket)


class RateLimiter:
    def __init__(self):
        self._hits = {}  # (user, bucket) -> [epoch_seconds, ...] 升序
        self._lock = threading.Lock()

    def consume(self, user_id, bucket, spec, now):
        """占用一个名额；超限则抛 ``RateLimitedError``（带算好的 Retry-After）。"""
        from .errors import RateLimitedError

        t = now.timestamp()
        key = (user_id, bucket)
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = []
                self._hits[key] = hits
            # ts + window <= now 的名额已经释放。
            cutoff = t - spec.window_s
            if hits and hits[0] <= cutoff:
                hits[:] = [ts for ts in hits if ts > cutoff]
            if len(hits) >= spec.limit:
                retry_after = math.ceil(hits[0] + spec.window_s - t)
                raise RateLimitedError(max(1, retry_after))
            hits.append(t)
            hits.sort()

    def peek_remaining(self, user_id, bucket, spec, now):
        """剩余名额，仅供调试/自测用，不占用名额。"""
        t = now.timestamp()
        with self._lock:
            hits = [ts for ts in self._hits.get((user_id, bucket), ()) if ts > t - spec.window_s]
        return max(0, spec.limit - len(hits))

    def reset(self):
        with self._lock:
            self._hits.clear()


rate_limiter = RateLimiter()
