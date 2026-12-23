from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from app.database.db import get_conn, query

REQS = Counter("documind_http_requests_total", "HTTP requests", ["method", "path", "status"])
LAT = Histogram("documind_http_request_seconds", "HTTP latency", ["method", "path"], buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30))


def render() -> tuple[bytes, str]:
    """Pipeline/usage gauges are read from Postgres at scrape time (no per-document labels: low cardinality)."""
    reg = CollectorRegistry()
    g_state = Gauge("documind_checkpoints", "Checkpoints by stage/state", ["stage", "state"], registry=reg)
    g_tok = Gauge("documind_tokens_total", "Tokens used", ["provider", "direction"], registry=reg)
    g_calls = Gauge("documind_provider_calls_total", "Provider calls", ["provider", "status"], registry=reg)
    g_docs = Gauge("documind_documents", "Documents by status", ["status"], registry=reg)
    g_oldest = Gauge("documind_oldest_pending_seconds", "Age of oldest pending/retry checkpoint", registry=reg)
    try:
        with get_conn() as conn:
            for r in query(conn, "SELECT stage, state, count(*) n FROM job_checkpoints GROUP BY 1,2"):
                g_state.labels(r["stage"], r["state"]).set(r["n"])
            for r in query(conn, "SELECT provider, coalesce(sum(tokens_in),0) i, coalesce(sum(tokens_out),0) o FROM usage_events GROUP BY 1"):
                g_tok.labels(r["provider"], "in").set(float(r["i"]))
                g_tok.labels(r["provider"], "out").set(float(r["o"]))
            for r in query(conn, "SELECT provider, status, count(*) n FROM usage_events GROUP BY 1,2"):
                g_calls.labels(r["provider"], r["status"]).set(r["n"])
            for r in query(conn, "SELECT status, count(*) n FROM documents WHERE deleted_at IS NULL GROUP BY 1"):
                g_docs.labels(r["status"]).set(r["n"])
            row = query(conn, "SELECT coalesce(extract(epoch FROM now()-min(updated_at)),0) a FROM job_checkpoints WHERE state IN ('pending','retry_wait')")
            g_oldest.set(float(row[0]["a"]) if row else 0)
    except Exception:
        pass
    return generate_latest(reg) + generate_latest(), CONTENT_TYPE_LATEST
