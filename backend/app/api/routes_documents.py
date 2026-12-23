import logging
import re
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

from app.api.deps import require_auth, tenant_user
from app.core.errors import PermanentError
from app.database.db import execute, get_conn, one, query
from app.ingestion import service
from app.retrieval import vector_store
from app.storage import object_store
from app.workers import tasks
from app.core.logging import log

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])

DOC_SQL = """
SELECT d.id, d.original_filename AS filename, d.status, d.page_count, d.size_bytes, d.reuse_count, d.warnings, d.created_at, d.updated_at,
       v.id AS version_id, j.id AS job_id, j.status AS job_status, j.error AS job_error,
       (SELECT count(*) FROM upload_aliases a WHERE a.document_id=d.id) AS alias_count,
       (SELECT count(*) FROM pages p WHERE p.version_id=v.id AND p.status='indexed') AS pages_indexed,
       (SELECT count(*) FROM pages p WHERE p.version_id=v.id AND p.status IN ('extracted','indexed')) AS pages_extracted,
       (SELECT count(*) FROM pages p WHERE p.version_id=v.id AND p.is_scanned) AS scanned_pages,
       (SELECT count(*) FROM tables_extracted t JOIN blocks b ON b.id=t.block_id JOIN pages p ON p.id=b.page_id WHERE p.version_id=v.id) AS tables_count,
       (SELECT count(*) FROM blocks b JOIN pages p ON p.id=b.page_id WHERE p.version_id=v.id AND b.block_type='figure') AS figures_count,
       (SELECT count(DISTINCT page_no) FROM job_checkpoints c WHERE c.job_id=j.id AND c.page_no>0 AND c.state='failed') AS failed_pages,
       (SELECT count(*) FROM chunks c WHERE c.version_id=v.id) AS chunks_count
FROM documents d
JOIN document_versions v ON v.id=d.current_version_id
LEFT JOIN LATERAL (SELECT * FROM jobs WHERE version_id=v.id ORDER BY created_at DESC LIMIT 1) j ON true
WHERE d.tenant_id=%s AND d.deleted_at IS NULL
"""


def _doc_row(r: dict) -> dict:
    total = r["page_count"] or 0
    r["extraction_coverage"] = round((r["pages_extracted"] / total) if total else 0, 4)
    r["index_coverage"] = round((r["pages_indexed"] / total) if total else 0, 4)
    r["queryable"] = r["status"] in ("ready", "ready_with_warnings")
    r["partial"] = bool(r["status"] == "ready_with_warnings" and r["failed_pages"])
    return r


def _get_doc(doc_id: uuid.UUID) -> dict:
    tenant_id, _ = tenant_user()
    with get_conn() as conn:
        row = one(conn, DOC_SQL + " AND d.id=%s", (tenant_id, doc_id))
    if not row:
        raise HTTPException(404, "document not found")
    return _doc_row(row)


@router.post("/documents/upload", status_code=202)
async def upload(file: UploadFile = File(...)):
    data = await file.read()
    try:
        res = service.register_upload(file.filename or "document.pdf", data)
    except PermanentError as e:
        raise HTTPException(status_code=413 if e.code == "too_large" else 400, detail={"code": e.code, "message": str(e)})
    if res["action"] == "new":
        with get_conn() as conn:
            ev = one(conn, "SELECT id FROM outbox_events WHERE job_id=%s AND published=false ORDER BY created_at LIMIT 1", (res["job_id"],))
        try:
            tasks.publish_job_start(res["job_id"], ev["id"] if ev else None)
        except Exception as e:  # broker down: the reconciler republishes unpublished outbox events
            logger.warning("enqueue failed, reconciler will retry: %s", e)
    elif res["action"] == "resume" and res["job_id"]:
        tasks.retry_job(res["job_id"])
    log(logger, "document upload registered", filename=file.filename, size_bytes=len(data), action=res["action"], document_id=str(res["document_id"]),
        job_id=str(res["job_id"]) if res.get("job_id") else None, pages=res.get("page_count"), deduplicated=res.get("deduplicated"))
    return res


@router.get("/documents")
def list_documents(limit: int = 100, offset: int = 0):
    tenant_id, _ = tenant_user()
    with get_conn() as conn:
        rows = query(conn, DOC_SQL + " ORDER BY d.created_at DESC LIMIT %s OFFSET %s", (tenant_id, min(limit, 500), offset))
        total = one(conn, "SELECT count(*) n FROM documents WHERE tenant_id=%s AND deleted_at IS NULL", (tenant_id,))["n"]
    return {"items": [_doc_row(r) for r in rows], "total": total}


@router.get("/documents/{doc_id}")
def get_document(doc_id: uuid.UUID):
    return _get_doc(doc_id)


@router.get("/documents/{doc_id}/pages")
def document_pages(doc_id: uuid.UUID):
    d = _get_doc(doc_id)
    with get_conn() as conn:
        pages = query(
            conn,
            """SELECT p.page_no, p.status, p.is_scanned, p.ocr_confidence, p.warnings, p.width, p.height, p.rotation,
                      (SELECT count(*) FROM blocks b WHERE b.page_id=p.id AND b.block_type IN ('text','ocr_text')) AS text_blocks,
                      (SELECT count(*) FROM blocks b WHERE b.page_id=p.id AND b.block_type='table') AS tables,
                      (SELECT count(*) FROM blocks b WHERE b.page_id=p.id AND b.block_type='figure') AS figures
               FROM pages p WHERE p.version_id=%s ORDER BY p.page_no""",
            (d["version_id"],),
        )
        cps = query(
            conn,
            """SELECT page_no, stage, state, attempt, error_code, error_detail FROM job_checkpoints
               WHERE job_id=%s AND page_no>0 AND (state<>'succeeded') ORDER BY page_no""",
            (d["job_id"],),
        ) if d["job_id"] else []
    by_page: dict[int, list] = {}
    for c in cps:
        by_page.setdefault(c["page_no"], []).append(c)
    for p in pages:
        p["open_checkpoints"] = by_page.get(p["page_no"], [])
    return {"document_id": doc_id, "pages": pages}


@router.get("/documents/{doc_id}/tables")
def document_tables(doc_id: uuid.UUID, page: int | None = None, limit: int = 200, offset: int = 0):
    d = _get_doc(doc_id)
    with get_conn() as conn:
        rows = query(
            conn,
            """SELECT t.id, p.page_no, t.title, t.unit_hint, t.header_rows, t.row_count, t.col_count, t.markdown, t.warnings,
                      t.logical_table_id, t.continuation_of, b.bbox, b.parser_version AS source, b.confidence
               FROM tables_extracted t JOIN blocks b ON b.id=t.block_id JOIN pages p ON p.id=b.page_id
               WHERE p.version_id=%s AND (%s::int IS NULL OR p.page_no=%s)
               ORDER BY p.page_no, (b.bbox->>1)::float LIMIT %s OFFSET %s""",
            (d["version_id"], page, page, min(limit, 500), offset),
        )
    return {"document_id": doc_id, "tables": rows}


def _range(header: str | None, size: int) -> tuple[int, int] | None:
    if not header:
        return None
    m = re.match(r"bytes=(\d*)-(\d*)", header)
    if not m:
        return None
    a, b = m.groups()
    if a == "" and b == "":
        return None
    if a == "":
        n = int(b)
        return max(0, size - n), size - 1
    start = int(a)
    end = int(b) if b else size - 1
    return start, min(end, size - 1)


@router.get("/documents/{doc_id}/file")
def document_file(doc_id: uuid.UUID, request: Request):
    d = _get_doc(doc_id)
    with get_conn() as conn:
        v = one(conn, "SELECT object_key FROM document_versions WHERE id=%s", (d["version_id"],))
    try:
        size = object_store.stat(v["object_key"]).size
    except Exception:
        raise HTTPException(404, "file missing from storage")
    rng = _range(request.headers.get("range"), size)
    headers = {"Accept-Ranges": "bytes", "Content-Type": "application/pdf", "Content-Disposition": f'inline; filename="{d["filename"]}"'}
    if rng:
        start, end = rng
        if start >= size:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        resp = object_store.open_range(v["object_key"], start, end - start + 1)
        headers.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(end - start + 1)})
        status = 206
    else:
        resp = object_store.open_range(v["object_key"], 0, 0)
        headers["Content-Length"] = str(size)
        status = 200

    def gen():
        try:
            for chunk in resp.stream(256 * 1024):
                yield chunk
        finally:
            resp.close()
            resp.release_conn()

    return StreamingResponse(gen(), status_code=status, headers=headers)


@router.get("/documents/{doc_id}/figures/{block_id}")
def figure_image(doc_id: uuid.UUID, block_id: uuid.UUID):
    d = _get_doc(doc_id)
    with get_conn() as conn:
        b = one(conn, """SELECT b.parser_version FROM blocks b JOIN pages p ON p.id=b.page_id
                         WHERE b.id=%s AND p.version_id=%s AND b.block_type='figure'""", (block_id, d["version_id"]))
    key = (b or {}).get("parser_version", "").split("|", 1)[-1] if b else ""
    if not key:
        raise HTTPException(404, "figure not found")
    return Response(object_store.get_bytes(key), media_type="image/png")


@router.delete("/documents/{doc_id}", status_code=202)
def delete_document(doc_id: uuid.UUID):
    d = _get_doc(doc_id)
    tenant_id, user_id = tenant_user()
    with get_conn() as conn:
        # Revoke immediately and free the dedup key so a re-upload starts clean.
        execute(conn, "UPDATE documents SET deleted_at=now(), pipeline_version=pipeline_version||'-deleted-'||%s, updated_at=now() WHERE id=%s",
                (uuid.uuid4().hex[:8], doc_id))
        execute(conn, "UPDATE jobs SET status='cancelled' WHERE version_id=%s AND status IN ('queued','running')", (d["version_id"],))
        execute(conn, "INSERT INTO audit_log (tenant_id, user_id, action, target_type, target_id) VALUES (%s,%s,'delete','document',%s)", (tenant_id, user_id, doc_id))
        row = one(conn, "SELECT object_key, checksum FROM document_versions WHERE id=%s", (d["version_id"],))
    try:
        vector_store.delete_version(str(d["version_id"]))
        object_store.delete_prefix(f"artifacts/{tenant_id}/{doc_id}/")
        object_store.delete_prefix(f"documents/{tenant_id}/{row['checksum']}/")
    except Exception as e:
        logger.warning("cleanup after delete incomplete: %s", e)
    return {"status": "deleted", "document_id": doc_id}
