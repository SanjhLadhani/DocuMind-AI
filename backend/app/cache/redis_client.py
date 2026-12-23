import threading

import redis

from app.core.config import get_settings

_cache: redis.Redis | None = None
_lock = threading.Lock()


def cache() -> redis.Redis:
    global _cache
    with _lock:
        if _cache is None:
            _cache = redis.Redis.from_url(get_settings().redis_cache_url, decode_responses=True)
        return _cache
