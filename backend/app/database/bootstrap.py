"""Single-tenant bootstrap: default tenant + user (auth is optional, see config)."""
import functools

from app.database.db import get_conn, one

DEFAULT_TENANT = "default"
DEFAULT_EMAIL = "admin@documind.local"


@functools.lru_cache
def default_ids() -> tuple:
    with get_conn() as conn:
        t = one(conn, "SELECT id FROM tenants WHERE name=%s", (DEFAULT_TENANT,))
        if not t:
            t = one(conn, "INSERT INTO tenants (name) VALUES (%s) RETURNING id", (DEFAULT_TENANT,))
        u = one(conn, "SELECT id FROM users WHERE email=%s", (DEFAULT_EMAIL,))
        if not u:
            u = one(
                conn,
                "INSERT INTO users (tenant_id, email, password_hash, role) VALUES (%s,%s,'-', 'admin') RETURNING id",
                (t["id"], DEFAULT_EMAIL),
            )
        return t["id"], u["id"]
