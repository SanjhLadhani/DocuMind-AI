import contextlib
import threading
import uuid
from typing import Any, Iterator

import psycopg2
import psycopg2.extras
import psycopg2.pool

from app.core.config import get_settings

psycopg2.extras.register_uuid()

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_lock = threading.Lock()


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    with _lock:
        if _pool is None:
            _pool = psycopg2.pool.ThreadedConnectionPool(1, 12, get_settings().dsn)
        return _pool


def reset_pool() -> None:
    """Call in forked children (Celery prefork) so they don't share sockets."""
    global _pool
    with _lock:
        _pool = None


@contextlib.contextmanager
def get_conn() -> Iterator[Any]:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def query(conn, sql: str, params: Any = None) -> list[dict]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()] if cur.description else []


def one(conn, sql: str, params: Any = None) -> dict | None:
    rows = query(conn, sql, params)
    return rows[0] if rows else None


def execute(conn, sql: str, params: Any = None) -> int:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount


def execute_values(conn, sql: str, rows: list[tuple], template: str | None = None, page_size: int = 500) -> None:
    if not rows:
        return
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, sql, rows, template=template, page_size=page_size)


def jsonb(value: Any) -> psycopg2.extras.Json:
    return psycopg2.extras.Json(value)


def new_id() -> uuid.UUID:
    return uuid.uuid4()
