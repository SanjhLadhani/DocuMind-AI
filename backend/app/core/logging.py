"""Structured logging.

Every line carries: UTC timestamp (ms), local timestamp with offset, level, service, logger, message and whatever
context is bound for the current job / page / stage / request. Output goes to
  * stdout (JSON, one object per line - what `docker compose logs` shows),
  * logs/<service>.jsonl   (JSON lines, rotating, machine readable),
  * logs/<service>.log     (one readable line per event, rotating).
Bind context with `with bind(job_id=..., page=3, stage="embed"): ...`; it is attached to every record logged inside.
"""
from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone

_ctx: contextvars.ContextVar[dict] = contextvars.ContextVar("log_ctx", default={})


def _service_name() -> str:
    if os.environ.get("SERVICE_NAME"):
        return os.environ["SERVICE_NAME"]
    argv = " ".join(sys.argv)
    if "celery" in argv and " beat" in argv:
        return "scheduler"
    if "celery" in argv:
        return "worker"
    if "uvicorn" in argv or "app.api" in argv:
        return "api"
    return "app"


SERVICE = _service_name()


class _Base(logging.Formatter):
    def fields(self, record: logging.LogRecord) -> dict:
        utc = datetime.fromtimestamp(record.created, timezone.utc)
        local = utc.astimezone()
        out = {
            "ts": utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(record.msecs):03d}Z",
            "ts_local": local.strftime("%Y-%m-%d %H:%M:%S.") + f"{int(record.msecs):03d} {local.strftime('%z')}",
            "level": record.levelname,
            "service": SERVICE,
            "logger": record.name,
            "event": record.getMessage(),
        }
        out.update(_ctx.get())
        extra = getattr(record, "ctx", None)
        if extra:
            out.update(extra)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return out


class JsonFormatter(_Base):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(self.fields(record), default=str)


class ReadableFormatter(_Base):
    SKIP = {"ts", "ts_local", "level", "service", "logger", "event", "exc"}

    def format(self, record: logging.LogRecord) -> str:
        f = self.fields(record)
        ctx = " ".join(f"{k}={v}" for k, v in f.items() if k not in self.SKIP)
        line = f"{f['ts_local']} | {f['level']:<7} | {f['service']:<9} | {f['logger']} | {f['event']}"
        if ctx:
            line += f" | {ctx}"
        if "exc" in f:
            line += "\n" + f["exc"]
        return line


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if getattr(root, "_documind", False):
        return
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    handlers[0].setFormatter(JsonFormatter())
    log_dir = os.environ.get("LOG_DIR", "/app/logs")
    try:
        os.makedirs(log_dir, exist_ok=True)
        for name, fmt in ((f"{SERVICE}.jsonl", JsonFormatter()), (f"{SERVICE}.log", ReadableFormatter())):
            h = logging.handlers.RotatingFileHandler(os.path.join(log_dir, name), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
            h.setFormatter(fmt)
            handlers.append(h)
    except OSError:  # read-only filesystem etc.: stdout logging still works
        pass
    root.handlers = handlers
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "chromadb", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._documind = True  # type: ignore[attr-defined]


@contextmanager
def bind(**fields):
    """Attach fields to every log record emitted inside the block (per thread / task via contextvars)."""
    token = _ctx.set({**_ctx.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _ctx.reset(token)


def log(logger: logging.Logger, event: str, level: int = logging.INFO, **ctx) -> None:
    logger.log(level, event, extra={"ctx": ctx})


class Timer:
    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.ms = int((time.perf_counter() - self.t0) * 1000)
