import json
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.api.deps import require_auth
from app.database.db import get_conn, one, query
from app.workers import tasks

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])


def job_snapshot(job_id) -> dict:
    with get_conn() as conn:
        j = one(
            conn,
            """SELECT j.id, j.status, j.error, j.page_count, j.created_at, j.updated_at, v.document_id, d.original_filename AS filename
               FROM jobs j JOIN document_versions v ON v.id=j.version_id JOIN documents d ON d.id=v.document_id WHERE j.id=%s""",
            (job_id,),
        )
        if not j:
            raise HTTPException(404, "job not found")
        stage_rows = query(conn, "SELECT stage, state, count(*) n FROM job_checkpoints WHERE job_id=%s AND page_no>0 GROUP BY stage, state", (job_id,))
        failed = query(
            conn,
            """SELECT page_no, stage, attempt, error_code, error_detail FROM job_checkpoints
               WHERE job_id=%s AND page_no>0 AND state IN ('failed','retry_wait') ORDER BY page_no LIMIT 100""",
            (job_id,),
        )
        usage = one(conn, """SELECT coalesce(sum(tokens_in),0) tokens_in, coalesce(sum(tokens_out),0) tokens_out, count(*) calls,
                                    count(*) FILTER (WHERE status<>'ok') errors, coalesce(avg(latency_ms),0)::int avg_latency_ms
                             FROM usage_events WHERE job_id=%s""", (job_id,))
    stages: dict[str, dict[str, int]] = {}
    for r in stage_rows:
        stages.setdefault(r["stage"], {})[r["state"]] = r["n"]
    total = j["page_count"] or 0
    done = stages.get("embed", {}).get("succeeded", 0)
    j["stages"] = stages
    j["pages_total"] = total
    j["pages_done"] = done
    j["progress"] = round(done / total, 4) if total else 0
    j["issues"] = failed
    j["usage"] = usage
    j["terminal"] = j["status"] in ("ready", "ready_with_warnings", "failed", "cancelled")
    return j


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID):
    return job_snapshot(job_id)


@router.post("/jobs/{job_id}/retry")
def retry(job_id: uuid.UUID):
    job_snapshot(job_id)
    n = tasks.retry_job(job_id)
    return {"job_id": job_id, "requeued_pages": n}


@router.get("/jobs/{job_id}/events")
def events(job_id: uuid.UUID):
    job_snapshot(job_id)

    def gen():
        last = None
        idle = 0
        while True:
            snap = job_snapshot(job_id)
            payload = json.dumps(snap, default=str)
            if payload != last:
                yield f"event: progress\ndata: {payload}\n\n"
                last = payload
                idle = 0
            else:
                idle += 1
                if idle % 10 == 0:
                    yield ": keepalive\n\n"
            if snap["terminal"]:
                yield "event: done\ndata: {}\n\n"
                return
            time.sleep(1.0)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
