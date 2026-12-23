"""Upload registration: validation, hashing, persistent dedup, job creation, outbox."""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import uuid

import pymupdf

from app.core.config import get_settings
from app.core.errors import PermanentError
from app.database.bootstrap import default_ids
from app.database.db import execute, get_conn, jsonb, new_id, one, query
from app.storage import object_store

logger = logging.getLogger(__name__)


def validate_pdf(data: bytes) -> int:
    s = get_settings()
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise PermanentError(f"file exceeds {s.max_upload_mb} MB", code="too_large")
    if not data.startswith(b"%PDF"):
        raise PermanentError("not a PDF file (bad signature)", code="bad_signature")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise PermanentError(f"unreadable PDF: {e}", code="corrupt_pdf")
    try:
        if doc.needs_pass or doc.is_encrypted:
            raise PermanentError("encrypted PDFs are not supported", code="encrypted")
        n = doc.page_count
    finally:
        doc.close()
    if n < 1:
        raise PermanentError("PDF has no pages", code="empty_pdf")
    if n > s.max_pages:
        raise PermanentError(f"PDF has {n} pages; limit is {s.max_pages}", code="too_many_pages")
    return n


def register_upload(filename: str, data: bytes) -> dict:
    """Returns {document_id, job_id, deduplicated, status, action}. Idempotent per (tenant, hash, pipeline)."""
    s = get_settings()
    pages = validate_pdf(data)
    file_hash = hashlib.sha256(data).hexdigest()
    tenant_id, user_id = default_ids()
    key = f"documents/{tenant_id}/{file_hash}/original.pdf"
    object_store.ensure_bucket()

    with get_conn() as conn:
        execute(conn, "SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{tenant_id}:{file_hash}",))
        existing = one(
            conn,
            "SELECT * FROM documents WHERE tenant_id=%s AND file_hash=%s AND pipeline_version=%s",
            (tenant_id, file_hash, s.pipeline_version),
        )
        if existing:
            execute(conn, "INSERT INTO upload_aliases (document_id, user_id, filename) VALUES (%s,%s,%s)", (existing["id"], user_id, filename))
            job = one(
                conn,
                """SELECT j.* FROM jobs j JOIN document_versions v ON v.id=j.version_id
                   WHERE v.document_id=%s ORDER BY j.created_at DESC LIMIT 1""",
                (existing["id"],),
            )
            if existing["deleted_at"]:
                execute(conn, "UPDATE documents SET deleted_at=NULL, updated_at=now() WHERE id=%s", (existing["id"],))
            execute(conn, "UPDATE documents SET reuse_count=reuse_count+1 WHERE id=%s", (existing["id"],))
            status = existing["status"]
            action = "reused" if status in ("ready", "ready_with_warnings") else "attached" if status in ("queued", "running") else "resume"
            return {"document_id": existing["id"], "job_id": job["id"] if job else None, "deduplicated": True,
                    "status": status, "action": action, "page_count": existing["page_count"]}

        doc_id, ver_id, job_id = new_id(), new_id(), new_id()
        execute(conn, """INSERT INTO documents (id, tenant_id, owner_id, original_filename, file_hash, pipeline_version, status, page_count, size_bytes, current_version_id)
                         VALUES (%s,%s,%s,%s,%s,%s,'queued',%s,%s,%s)""",
                (doc_id, tenant_id, user_id, filename, file_hash, s.pipeline_version, pages, len(data), ver_id))
        execute(conn, "INSERT INTO upload_aliases (document_id, user_id, filename) VALUES (%s,%s,%s)", (doc_id, user_id, filename))
        # Artifact first (deterministic key), then the DB rows that point at it.
        object_store.put_bytes(key, data, "application/pdf")
        execute(conn, "INSERT INTO document_versions (id, document_id, version_no, object_key, checksum) VALUES (%s,%s,1,%s,%s)",
                (ver_id, doc_id, key, file_hash))
        execute(conn, "INSERT INTO jobs (id, version_id, status, page_count) VALUES (%s,%s,'queued',%s)", (job_id, ver_id, pages))
        execute(conn, "INSERT INTO outbox_events (job_id, event_type, payload) VALUES (%s,'job.start',%s)", (job_id, jsonb({"job_id": str(job_id)})))
        execute(conn, "INSERT INTO audit_log (tenant_id, user_id, action, target_type, target_id, detail) VALUES (%s,%s,'upload','document',%s,%s)",
                (tenant_id, user_id, doc_id, jsonb({"filename": filename, "pages": pages, "hash": file_hash})))
    return {"document_id": doc_id, "job_id": job_id, "deduplicated": False, "status": "queued", "action": "new", "page_count": pages}


_pdf_cache_dir = os.path.join(tempfile.gettempdir(), "documind_pdfs")


def local_pdf_path(version_id: uuid.UUID | str) -> str:
    """Download the original PDF once per worker host."""
    os.makedirs(_pdf_cache_dir, exist_ok=True)
    path = os.path.join(_pdf_cache_dir, f"{version_id}.pdf")
    if os.path.exists(path):
        return path
    with get_conn() as conn:
        v = one(conn, "SELECT object_key, checksum FROM document_versions WHERE id=%s", (version_id,))
    tmp = path + f".{uuid.uuid4().hex}.tmp"
    object_store.download_to(v["object_key"], tmp)
    os.replace(tmp, path)
    return path
