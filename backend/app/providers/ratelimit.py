"""Shared (cross-process) sliding-window RPM/TPM limiter on Redis, plus a tiny circuit breaker."""
from __future__ import annotations

import logging
import time
import uuid

from app.cache.redis_client import cache
from app.core.errors import RateLimited

logger = logging.getLogger(__name__)


class SlidingWindowLimiter:
    def __init__(self, name: str, rpm: int, tpm: int = 0, window: int = 60):
        self.name, self.rpm, self.tpm, self.window = name, rpm, tpm, window

    def _keys(self):
        return f"rl:{self.name}:req", f"rl:{self.name}:tok"

    def acquire(self, est_tokens: int = 0, max_wait: float = 90.0) -> float:
        """Blocks until capacity is available; returns seconds waited. Raises RateLimited after max_wait."""
        r = cache()
        rk, tk = self._keys()
        start = time.time()
        while True:
            now = time.time()
            r.zremrangebyscore(rk, 0, now - self.window)
            r.zremrangebyscore(tk, 0, now - self.window)
            used_req = r.zcard(rk)
            used_tok = sum(int(m.split(":")[1]) for m in r.zrange(tk, 0, -1)) if self.tpm else 0
            req_ok = not self.rpm or used_req < self.rpm
            tok_ok = not self.tpm or used_tok + est_tokens <= self.tpm or used_tok == 0
            if req_ok and tok_ok:
                member = f"{uuid.uuid4().hex}"
                r.zadd(rk, {member: now})
                if self.tpm:
                    r.zadd(tk, {f"{uuid.uuid4().hex}:{est_tokens}": now})
                r.expire(rk, self.window * 2)
                r.expire(tk, self.window * 2)
                return time.time() - start
            if time.time() - start > max_wait:
                raise RateLimited(f"{self.name}: local rate limit not available within {max_wait:.0f}s", retry_after=5)
            oldest = r.zrange(rk, 0, 0, withscores=True)
            wait = (oldest[0][1] + self.window - now) if oldest else 1.0
            time.sleep(min(max(wait, 0.25), 5.0))


class CircuitBreaker:
    """Opens after N consecutive failures for `cooldown` seconds (state in Redis so all workers agree)."""

    def __init__(self, name: str, threshold: int = 5, cooldown: int = 30):
        self.k_fail, self.k_open = f"cb:{name}:fails", f"cb:{name}:open"
        self.threshold, self.cooldown = threshold, cooldown

    def is_open(self) -> bool:
        try:
            return bool(cache().exists(self.k_open))
        except Exception:
            return False

    def success(self) -> None:
        try:
            cache().delete(self.k_fail)
        except Exception:
            pass

    def failure(self) -> None:
        try:
            r = cache()
            n = r.incr(self.k_fail)
            r.expire(self.k_fail, 120)
            if n >= self.threshold:
                r.setex(self.k_open, self.cooldown, "1")
                r.delete(self.k_fail)
        except Exception:
            pass
