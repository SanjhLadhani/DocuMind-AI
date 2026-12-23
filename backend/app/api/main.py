import logging
import uuid
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.core.config import get_settings
from app.core.logging import bind, log, setup_logging
from app.monitoring import metrics

setup_logging()
logger = logging.getLogger("documind.api")
s = get_settings()

app = FastAPI(title="DocuMind AI", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in s.cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
)


@app.on_event("startup")
def startup() -> None:
    from app.database.bootstrap import default_ids
    from app.database.migrate import run_migrations
    from app.storage import object_store

    applied = run_migrations()
    default_ids()
    for _ in range(30):
        try:
            object_store.ensure_bucket()
            break
        except Exception as e:  # MinIO still booting
            logger.warning("waiting for object store: %s", e)
            time.sleep(2)
    logger.info("startup complete, migrations applied: %s", applied)


@app.middleware("http")
async def observe(request: Request, call_next):
    t0 = time.time()
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    with bind(request_id=rid):
        try:
            resp = await call_next(request)
        except Exception:
            logger.exception("unhandled error on %s", request.url.path)
            return JSONResponse({"detail": "internal error"}, status_code=500, headers={"X-Request-ID": rid})
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        ms = int((time.time() - t0) * 1000)
        metrics.REQS.labels(request.method, path, str(resp.status_code)).inc()
        metrics.LAT.labels(request.method, path).observe(time.time() - t0)
        if not path.startswith("/health") and path != "/metrics":
            log(logger, "http request", method=request.method, path=request.url.path, route=path, status=resp.status_code, duration_ms=ms,
                client=request.client.host if request.client else None)
        resp.headers["X-Request-ID"] = rid
        return resp


from app.api import routes_admin, routes_chat, routes_citations, routes_documents, routes_jobs  # noqa: E402

for r in (routes_documents.router, routes_jobs.router, routes_chat.router, routes_citations.router, routes_admin.router):
    app.include_router(r)


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    checks: dict[str, str] = {}
    from app.cache.redis_client import cache
    from app.database.db import get_conn, one
    from app.retrieval import vector_store
    from app.storage import object_store

    def probe(name, fn):
        try:
            fn()
            checks[name] = "ok"
        except Exception as e:
            checks[name] = f"error: {str(e)[:120]}"

    def _pg():
        with get_conn() as c:
            one(c, "SELECT 1")

    probe("postgres", _pg)
    probe("redis", lambda: cache().ping())
    probe("object_store", lambda: object_store.client().bucket_exists(s.minio_bucket))
    probe("chroma", lambda: vector_store.client().heartbeat())
    probe("gemini_key", lambda: (_ for _ in ()).throw(RuntimeError("missing")) if not (s.gemini_api_key or s.groq_api_key) else None)
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)


@app.get("/metrics")
def prom():
    body, ctype = metrics.render()
    return Response(body, media_type=ctype)
