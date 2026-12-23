import logging

from app.core.logging import bind, log

from app.database.db import execute, get_conn, jsonb, one, query
from app.ingestion import pipeline
from app.workers.celery_app import celery

logger = logging.getLogger(__name__)


@celery.task(name="app.workers.tasks.start_job", bind=True, max_retries=5)
def start_job(self, job_id: str):
    with bind(job_id=job_id, task="start_job", task_id=self.request.id):
        pages = pipeline.start_job(job_id)
        log(logger, "job started: pages queued", pages=len(pages), first_page=pages[0] if pages else None, last_page=pages[-1] if pages else None)
        for p in pages:
            process_page.delay(job_id, p)
        if not pages:
            pipeline.maybe_finalize(job_id)
        return len(pages)


@celery.task(name="app.workers.tasks.process_page", bind=True, max_retries=60)
def process_page(self, job_id: str, page_no: int):
    with bind(job_id=job_id, page=page_no, task="process_page", task_id=self.request.id, attempt_no=self.request.retries + 1):
        try:
            pipeline.run_page(job_id, page_no)
        except pipeline.StageRetry as r:
            log(logger, "page will be retried", level=logging.WARNING, retry_in_s=round(r.delay))
            raise self.retry(countdown=r.delay, exc=r)
        if pipeline.maybe_finalize(job_id):
            log(logger, "job finalized by this page")


def publish_job_start(job_id, event_id=None) -> None:
    start_job.delay(str(job_id))
    if event_id:
        with get_conn() as conn:
            execute(conn, "UPDATE outbox_events SET published=true WHERE id=%s", (event_id,))


def requeue_pages(job_id, pages: list[int]) -> None:
    for p in pages:
        process_page.delay(str(job_id), p)


@celery.task(name="app.workers.tasks.reconcile")
def reconcile():
    """Repairs lost messages: unpublished outbox events, expired leases, idle pending work, missed finalizers."""
    n = {"outbox": 0, "stale": 0, "idle": 0, "finalized": 0, "backfill": 0}
    with get_conn() as conn:
        events = query(conn, "SELECT id, job_id FROM outbox_events WHERE published=false AND event_type='job.start' AND created_at < now() - interval '15 seconds' LIMIT 50")
    for e in events:
        publish_job_start(e["job_id"], e["id"])
        n["outbox"] += 1
    with get_conn() as conn:
        stale = query(
            conn,
            """UPDATE job_checkpoints SET state='retry_wait', error_code='lease_expired', lease_owner=NULL, lease_expires_at=NULL, updated_at=now()
               WHERE state='running' AND lease_expires_at < now() RETURNING job_id, page_no""",
        )
        idle = query(
            conn,
            """SELECT DISTINCT c.job_id, c.page_no FROM job_checkpoints c JOIN jobs j ON j.id=c.job_id
               WHERE j.status='running' AND c.page_no>0 AND c.state IN ('pending','retry_wait')
                 AND c.updated_at < now() - interval '120 seconds' AND (c.lease_expires_at IS NULL OR c.lease_expires_at < now() - interval '60 seconds')
               LIMIT 200""",
        )
        stuck = query(
            conn,
            """SELECT j.id FROM jobs j WHERE j.status='running' AND j.updated_at < now() - interval '60 seconds'
               AND NOT EXISTS (SELECT 1 FROM job_checkpoints c WHERE c.job_id=j.id AND c.page_no>0 AND c.state IN ('pending','running','retry_wait'))""",
        )
    with get_conn() as conn:
        backfill = query(
            conn,
            """SELECT job_id, page_no FROM job_checkpoints WHERE stage='embed' AND error_code='embed_deferred' AND state='retry_wait'
               AND lease_expires_at <= now() ORDER BY lease_expires_at LIMIT 40""",
        )
    for jid, pno in {(str(x["job_id"]), x["page_no"]) for x in stale + idle + backfill}:
        process_page.delay(jid, pno)
    n["backfill"] = len(backfill)
    n["stale"], n["idle"] = len(stale), len(idle)
    for j in stuck:
        if pipeline.maybe_finalize(j["id"]):
            n["finalized"] += 1
    if any(n.values()):
        logger.info("reconciled %s", n)
    return n


def retry_job(job_id) -> int:
    """Re-run only what has not succeeded: failed/waiting/expired stages are reset, finished pages are untouched."""
    with get_conn() as conn:
        execute(
            conn,
            """UPDATE job_checkpoints SET state='pending', attempt=0, error_code=NULL, error_detail=NULL, lease_owner=NULL,
                      lease_expires_at=NULL, updated_at=now()
               WHERE job_id=%s AND (state IN ('failed','retry_wait') OR (state='running' AND lease_expires_at < now()))""",
            (job_id,),
        )
        execute(conn, "UPDATE failed_task_registry SET resolved_at=now() WHERE job_id=%s AND resolved_at IS NULL", (job_id,))
        execute(conn, "UPDATE jobs SET status='running', error=NULL, updated_at=now() WHERE id=%s AND status IN ('failed','queued','running')", (job_id,))
        execute(
            conn,
            """UPDATE documents SET status='running', updated_at=now() WHERE status='failed'
               AND current_version_id IN (SELECT version_id FROM jobs WHERE id=%s)""",
            (job_id,),
        )
    pages = pipeline.start_job(job_id)
    requeue_pages(job_id, pages)
    if not pages:
        pipeline.maybe_finalize(job_id)
    return len(pages)


def reindex_embeddings() -> dict:
    """After switching the embedding model: re-embed every live document. Extraction output is reused untouched."""
    queued = 0
    with get_conn() as conn:
        rows = query(
            conn,
            """SELECT j.id AS job_id, d.id AS document_id, d.status FROM documents d
               JOIN document_versions v ON v.id=d.current_version_id
               JOIN LATERAL (SELECT id FROM jobs WHERE version_id=v.id ORDER BY created_at DESC LIMIT 1) j ON true
               WHERE d.deleted_at IS NULL AND d.status IN ('ready','ready_with_warnings')""",
        )
        plan = []
        for r in rows:
            pages = query(
                conn,
                """UPDATE job_checkpoints SET state='pending', attempt=0, error_code=NULL, error_detail=NULL, lease_owner=NULL,
                          lease_expires_at=NULL, updated_at=now()
                   WHERE job_id=%s AND stage='embed' AND state IN ('succeeded','retry_wait') RETURNING page_no""",
                (r["job_id"],),
            )
            execute(conn, "UPDATE pages SET warnings=array_remove(warnings, %s) WHERE version_id=(SELECT version_id FROM jobs WHERE id=%s)",
                    (pipeline.DEFER_WARNING, r["job_id"]))
            doc = one(conn, "SELECT warnings FROM documents WHERE id=%s", (r["document_id"],))
            warns = [w for w in (doc["warnings"] or []) if w.get("type") != "semantic_index_deferred"]
            status = "ready" if (not warns and r["status"] == "ready_with_warnings") else r["status"]
            execute(conn, "UPDATE documents SET warnings=%s, status=%s, updated_at=now() WHERE id=%s", (jsonb(warns), status, r["document_id"]))
            plan.append((r["job_id"], sorted(p["page_no"] for p in pages)))
    for job_id, pages in plan:
        requeue_pages(job_id, pages)
        queued += len(pages)
    return {"documents": len(plan), "pages_queued": queued}
