from fastapi import APIRouter, Depends

from app.api.deps import require_auth
from app.database.db import get_conn, one, query

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])

# A failed model call counts as recovered when the same request (trace, chat session or ingestion job) made a
# successful call for the same purpose within this window, i.e. a fallback model or a retry absorbed it, or when the
# chat session still produced a reply (answer or refusal) afterwards.
RECOVERY_WINDOW = "interval '10 minutes'"

ERROR_CLASS = """CASE
    WHEN f.error ILIKE '%%429%%' OR f.error ILIKE '%%rate limit%%' OR f.error ILIKE '%%RESOURCE_EXHAUSTED%%' OR f.error ILIKE '%%quota%%' THEN 'rate_limited'
    WHEN f.error ILIKE '%%503%%' OR f.error ILIKE '%%UNAVAILABLE%%' OR f.error ILIKE '%%overloaded%%' THEN 'provider_unavailable'
    WHEN f.error ILIKE '%%404%%' OR f.error ILIKE '%%NOT_FOUND%%' OR f.error ILIKE '%%no longer available%%' THEN 'model_unavailable'
    WHEN f.error ILIKE '%%json%%' THEN 'invalid_output'
    WHEN f.error ILIKE '%%timed out%%' OR f.error ILIKE '%%timeout%%' THEN 'timeout'
    WHEN f.error ILIKE '%%Errno%%' OR f.error ILIKE '%%connect%%' OR f.error ILIKE '%%Name or service%%' THEN 'network'
    WHEN f.error ILIKE '%%413%%' OR f.error ILIKE '%%too large%%' THEN 'request_too_large'
    ELSE 'other' END"""

RECOVERED = f"""(
    EXISTS (SELECT 1 FROM usage_events o WHERE o.status = 'ok' AND o.purpose IS NOT DISTINCT FROM f.purpose
            AND o.created_at >= f.created_at AND o.created_at < f.created_at + {RECOVERY_WINDOW}
            AND ((f.trace_id IS NOT NULL AND o.trace_id = f.trace_id) OR (f.session_id IS NOT NULL AND o.session_id = f.session_id)
                 OR (f.job_id IS NOT NULL AND o.job_id = f.job_id)))
    OR (f.session_id IS NOT NULL AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id = f.session_id AND m.role = 'assistant'
            AND m.created_at >= f.created_at AND m.created_at < f.created_at + {RECOVERY_WINDOW})))"""


@router.post("/admin/reindex", status_code=202)
def reindex():
    """Re-embed all documents with the currently configured embedding model (after changing EMBEDDING_* settings)."""
    from app.workers import tasks

    return tasks.reindex_embeddings()


@router.get("/admin/usage")
def usage():
    with get_conn() as conn:
        by_purpose = query(
            conn,
            """SELECT coalesce(purpose,'-') purpose, provider, model, count(*) calls, coalesce(sum(tokens_in),0) tokens_in,
                      coalesce(sum(tokens_out),0) tokens_out, count(*) FILTER (WHERE status<>'ok') failures,
                      coalesce(avg(latency_ms),0)::int avg_latency_ms
               FROM usage_events GROUP BY 1,2,3 ORDER BY calls DESC""",
        )
        per_doc = query(
            conn,
            """SELECT d.id AS document_id, d.original_filename AS filename, d.status, d.page_count,
                      coalesce(sum(u.tokens_in),0) tokens_in, coalesce(sum(u.tokens_out),0) tokens_out, count(u.id) api_calls,
                      count(u.id) FILTER (WHERE u.status<>'ok') api_failures,
                      round(extract(epoch FROM (max(j.updated_at) - min(j.created_at))))::int AS processing_seconds,
                      (SELECT count(*) FROM job_checkpoints c WHERE c.job_id=max(j.id::text)::uuid AND c.state='failed') AS failed_stages
               FROM documents d JOIN document_versions v ON v.document_id=d.id JOIN jobs j ON j.version_id=v.id
               LEFT JOIN usage_events u ON u.job_id=j.id
               WHERE d.deleted_at IS NULL GROUP BY d.id ORDER BY d.created_at DESC""",
        )
        # every question ends in exactly one of: answered, refused, or no stored reply (error or stopped), so these reconcile
        queries = one(
            conn,
            """SELECT count(*) FILTER (WHERE role='user') questions,
                      count(*) FILTER (WHERE role='assistant' AND refused) refusals,
                      count(*) FILTER (WHERE role='assistant' AND NOT refused) answered,
                      count(*) FILTER (WHERE role='assistant' AND NOT refused AND (meta->>'cached')::boolean IS TRUE) cached
               FROM chat_messages""",
        )
        queries["no_reply"] = max(0, (queries["questions"] or 0) - (queries["answered"] or 0) - (queries["refusals"] or 0))
        answer_types = query(
            conn,
            """SELECT coalesce(meta->>'type', 'unclassified') AS type, count(*) n FROM chat_messages
               WHERE role='assistant' AND NOT refused GROUP BY 1 ORDER BY n DESC""",
        )
        refusal_reasons = query(
            conn,
            """SELECT coalesce(meta->>'reason', 'unspecified') AS reason, count(*) n FROM chat_messages
               WHERE role='assistant' AND refused GROUP BY 1 ORDER BY n DESC""",
        )
        outcomes_by_day = query(
            conn,
            """SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day,
                      count(*) FILTER (WHERE role='user') questions,
                      count(*) FILTER (WHERE role='assistant' AND NOT refused) answered,
                      count(*) FILTER (WHERE role='assistant' AND refused) refused
               FROM chat_messages WHERE created_at >= now() - interval '30 days' GROUP BY 1 ORDER BY 1""",
        )
        for d in outcomes_by_day:
            d["no_reply"] = max(0, d["questions"] - d["answered"] - d["refused"])
        qusage = one(conn, """SELECT coalesce(sum(tokens_in),0) tokens_in, coalesce(sum(tokens_out),0) tokens_out, count(*) calls,
                                     count(*) FILTER (WHERE status<>'ok') failures, coalesce(avg(latency_ms),0)::int avg_latency_ms
                              FROM usage_events WHERE session_id IS NOT NULL""")
        latency = query(
            conn,
            """SELECT coalesce(purpose,'-') purpose, count(*) calls,
                      percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms)::int p50_ms,
                      percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)::int p95_ms
               FROM usage_events WHERE status='ok' AND latency_ms IS NOT NULL GROUP BY 1 ORDER BY calls DESC""",
        )
        stages = query(conn, "SELECT stage, state, count(*) n FROM job_checkpoints WHERE page_no>0 GROUP BY 1,2 ORDER BY 1,2")
        stages_by_scope = query(
            conn,
            """SELECT CASE WHEN d.deleted_at IS NULL THEN 'active' ELSE 'deleted' END AS scope, c.stage, c.state, count(*) n
               FROM job_checkpoints c JOIN jobs j ON j.id=c.job_id JOIN document_versions v ON v.id=j.version_id
               JOIN documents d ON d.id=v.document_id WHERE c.page_no>0 GROUP BY 1,2,3 ORDER BY 1,2,3""",
        )
        model_failures = query(
            conn,
            f"""SELECT f.id, f.created_at, f.provider, f.model, coalesce(f.purpose,'-') purpose,
                       CASE WHEN f.session_id IS NOT NULL THEN 'question' WHEN f.job_id IS NOT NULL THEN 'ingestion' ELSE 'other' END AS context,
                       {ERROR_CLASS} AS error_class, left(f.error, 400) AS error, {RECOVERED} AS recovered,
                       d.original_filename AS filename
                FROM usage_events f
                LEFT JOIN jobs j ON j.id=f.job_id LEFT JOIN document_versions v ON v.id=j.version_id LEFT JOIN documents d ON d.id=v.document_id
                WHERE f.status<>'ok' ORDER BY f.created_at DESC LIMIT 300""",
        )
        reliability = one(
            conn,
            f"""SELECT count(*) total, count(*) FILTER (WHERE {RECOVERED}) recovered FROM usage_events f WHERE f.status<>'ok'""",
        )
        reliability["unresolved"] = (reliability["total"] or 0) - (reliability["recovered"] or 0)
        reliability["by_class"] = query(
            conn,
            f"""SELECT {ERROR_CLASS} AS error_class, count(*) total, count(*) FILTER (WHERE {RECOVERED}) recovered
                FROM usage_events f WHERE f.status<>'ok' GROUP BY 1 ORDER BY total DESC""",
        )
        recent_fail = query(
            conn,
            """SELECT r.id, r.job_id, r.reason, r.attempts, r.created_at, r.resolved_at, c.page_no, c.stage, c.state AS checkpoint_state,
                      c.error_code, d.id AS document_id, d.original_filename AS filename, (d.deleted_at IS NOT NULL) AS document_deleted
               FROM failed_task_registry r LEFT JOIN job_checkpoints c ON c.id=r.checkpoint_id
               JOIN jobs j ON j.id=r.job_id JOIN document_versions v ON v.id=j.version_id JOIN documents d ON d.id=v.document_id
               ORDER BY r.created_at DESC LIMIT 200""",
        )
    return {"by_purpose": by_purpose, "per_document": per_doc, "queries": queries, "answer_types": answer_types,
            "refusal_reasons": refusal_reasons, "outcomes_by_day": outcomes_by_day, "query_usage": qusage, "latency": latency,
            "stage_states": stages, "stage_states_by_scope": stages_by_scope, "reliability": reliability,
            "model_failures": model_failures, "failed_task_registry": recent_fail}
