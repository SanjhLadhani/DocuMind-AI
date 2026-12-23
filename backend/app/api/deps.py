import hmac

from fastapi import Header, HTTPException

from app.core.config import get_settings


def require_auth(x_api_key: str | None = Header(default=None)) -> None:
    s = get_settings()
    if not s.api_auth_enabled:
        return
    if not x_api_key or not s.api_secret_key or not hmac.compare_digest(x_api_key, s.api_secret_key):
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def tenant_user() -> tuple:
    from app.database.bootstrap import default_ids

    return default_ids()
