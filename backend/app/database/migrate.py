import logging
import pathlib
import time

import psycopg2

from app.core.config import get_settings

logger = logging.getLogger(__name__)
MIGRATIONS_DIRS = [pathlib.Path("/migrations"), pathlib.Path(__file__).resolve().parents[3] / "migrations"]


def _dir() -> pathlib.Path:
    for d in MIGRATIONS_DIRS:
        if d.is_dir() and list(d.glob("*.sql")):
            return d
    raise RuntimeError("migrations directory not found")


def wait_for_db(timeout: int = 60) -> None:
    deadline = time.time() + timeout
    while True:
        try:
            psycopg2.connect(get_settings().dsn).close()
            return
        except psycopg2.OperationalError:
            if time.time() > deadline:
                raise
            time.sleep(1)


def run_migrations() -> list[str]:
    wait_for_db()
    applied_now: list[str] = []
    conn = psycopg2.connect(get_settings().dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(727001)")
            cur.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())"
            )
            conn.commit()
            cur.execute("SELECT name FROM schema_migrations")
            done = {r[0] for r in cur.fetchall()}
            # Databases created before the runner existed already have 0001 applied.
            cur.execute("SELECT to_regclass('public.tenants')")
            if cur.fetchone()[0] and "0001_init.sql" not in done:
                cur.execute("INSERT INTO schema_migrations (name) VALUES ('0001_init.sql')")
                done.add("0001_init.sql")
            conn.commit()
            for path in sorted(_dir().glob("*.sql")):
                if path.name in done:
                    continue
                cur.execute(path.read_text(encoding="utf-8"))
                cur.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                conn.commit()
                applied_now.append(path.name)
                logger.info("applied migration %s", path.name)
            cur.execute("SELECT pg_advisory_unlock(727001)")
            conn.commit()
    finally:
        conn.close()
    return applied_now


if __name__ == "__main__":
    print("applied:", run_migrations())
