"""Page-level ETL stages with durable checkpoints. Stage bodies are idempotent; every stage commits its
database effects and its checkpoint in ONE transaction, after the artifacts are written."""
from __future__ import annotations

import hashlib
import json
import logging
import random
import socket
import time
import uuid

import pymupdf

from app.cache.redis_client import cache
from app.core.config import get_settings
from app.core.errors import PermanentError, TransientError
from app.core.logging import log
from app.database.db import execute, execute_values, get_conn, jsonb, new_id, one, query
from app.extraction.pdf_extractor import extract_page
from app.ingestion.service import local_pdf_path
from app.providers.gemini import get_gateway, set_usage_context
from app.retrieval import vector_store
from app.storage import object_store
from app.transformation import chunker
from app.transformation.numbers import parse_cell, scale_from_text

logger = logging.getLogger(__name__)
WORKER_ID = f"{socket.gethostname()}:{uuid.uuid4().hex[:6]}"
STAGES = ("extract", "figure", "embed")
TERMINAL = ("succeeded", "skipped", "failed")
_open_docs: dict[str, pymupdf.Document] = {}


# ---------------------------------------------------------------- helpers
def _doc(path: str) -> pymupdf.Document:
    d = _open_docs.get(path)
    if d is None:
        if len(_open_docs) > 2:
            for k in list(_open_docs):
                _open_docs.pop(k).close()
        d = _open_docs[path] = pymupdf.open(path)
    return d


def maybe_fault(job_id, stage: str, page_no: int) -> None:
    """Test-only fault injection: DEBUG_FAULTS='embed:5:2' fails stage 'embed' of page 5 twice."""
    spec = get_settings().debug_faults
    if not spec:
        return
    for item in spec.split(","):
        try:
            st, pg, times = item.split(":")
        except ValueError:
            continue
        if st == stage and int(pg) == page_no:
            n = cache().incr(f"fault:{job_id}:{stage}:{page_no}")
            if n <= int(times):
                raise TransientError(f"injected fault #{n} on {stage} page {page_no}", retry_after=1, code="injected")


def job_context(job_id) -> dict:
    with get_conn() as conn:
        r = one(
            conn,
            """SELECT j.id job_id, j.version_id, v.document_id, d.tenant_id, d.original_filename, d.pipeline_version, d.page_count
               FROM jobs j JOIN document_versions v ON v.id=j.version_id JOIN documents d ON d.id=v.document_id WHERE j.id=%s""",
            (job_id,),
        )
    if not r:
        raise PermanentError("job not found", code="no_job")
    set_usage_context(tenant_id=r["tenant_id"], job_id=r["job_id"], version_id=r["version_id"])
    return r


def doc_label(filename: str) -> str:
    return filename.rsplit(".", 1)[0] if filename.lower().endswith(".pdf") else filename


def artifact_prefix(ctx: dict, page_no: int) -> str:
    return f"artifacts/{ctx['tenant_id']}/{ctx['document_id']}/{ctx['pipeline_version']}/p{page_no:04d}"


# ---------------------------------------------------------------- checkpoints
def ensure_checkpoint(conn, job_id, page_no: int, stage: str, pv: str) -> None:
    execute(
        conn,
        """INSERT INTO job_checkpoints (job_id, page_no, stage, pipeline_version, state) VALUES (%s,%s,%s,%s,'pending')
           ON CONFLICT (job_id, page_no, stage, pipeline_version) DO NOTHING""",
        (job_id, page_no, stage, pv),
    )


def acquire(job_id, page_no: int, stage: str, pv: str) -> dict | None:
    s = get_settings()
    with get_conn() as conn:
        return one(
            conn,
            """UPDATE job_checkpoints SET state='running', lease_owner=%s, lease_expires_at=now()+(%s||' seconds')::interval,
                      attempt=attempt+1, updated_at=now()
               WHERE job_id=%s AND page_no=%s AND stage=%s AND pipeline_version=%s
                 AND ((state='pending')
                      OR (state='retry_wait' AND (lease_expires_at IS NULL OR lease_expires_at <= now()))
                      OR (state='running' AND lease_expires_at < now()))
               RETURNING *""",
            (WORKER_ID, s.lease_seconds, job_id, page_no, stage, pv),
        )


def mark_retry(job_id, page_no, stage, pv, err: TransientError, delay: float) -> None:
    with get_conn() as conn:
        execute(
            conn,
            """UPDATE job_checkpoints SET state='retry_wait', error_code=%s, error_detail=%s, lease_owner=NULL,
                      lease_expires_at=now()+(%s||' seconds')::interval, updated_at=now()
               WHERE job_id=%s AND page_no=%s AND stage=%s AND pipeline_version=%s""",
            (err.code, str(err)[:500], int(delay), job_id, page_no, stage, pv),
        )


def mark_failed(job_id, page_no, stage, pv, code: str, detail: str, attempts: int) -> None:
    with get_conn() as conn:
        cp = one(
            conn,
            """UPDATE job_checkpoints SET state='failed', error_code=%s, error_detail=%s, lease_owner=NULL, updated_at=now()
               WHERE job_id=%s AND page_no=%s AND stage=%s AND pipeline_version=%s RETURNING id""",
            (code, detail[:500], job_id, page_no, stage, pv),
        )
        if cp:
            execute(
                conn,
                "INSERT INTO failed_task_registry (job_id, checkpoint_id, reason, attempts) VALUES (%s,%s,%s,%s)",
                (job_id, cp["id"], f"{code}: {detail[:300]}", attempts),
            )


def backoff_seconds(attempt: int, retry_after: float | None) -> float:
    base = min(300.0, 5.0 * (2 ** max(0, attempt - 1)))
    return max(retry_after or 0.0, base) + random.uniform(0, 3)


# ---------------------------------------------------------------- stage: extract
def _clear_page(conn, page_id) -> None:
    execute(conn, "DELETE FROM chunk_embeddings WHERE chunk_id IN (SELECT c.id FROM chunks c JOIN blocks b ON b.id=c.block_id WHERE b.page_id=%s)", (page_id,))
    execute(conn, "DELETE FROM chunks WHERE block_id IN (SELECT id FROM blocks WHERE page_id=%s)", (page_id,))
    execute(conn, "DELETE FROM table_cells WHERE table_id IN (SELECT t.id FROM tables_extracted t JOIN blocks b ON b.id=t.block_id WHERE b.page_id=%s)", (page_id,))
    execute(conn, "DELETE FROM tables_extracted WHERE block_id IN (SELECT id FROM blocks WHERE page_id=%s)", (page_id,))
    execute(conn, "DELETE FROM blocks WHERE page_id=%s", (page_id,))


def stage_extract(ctx: dict, page_no: int, cp: dict) -> None:
    maybe_fault(ctx["job_id"], "extract", page_no)
    pdf = local_pdf_path(ctx["version_id"])
    doc = _doc(pdf)
    px, crops = extract_page(doc, page_no - 1)

    prefix = artifact_prefix(ctx, page_no)
    payload = json.dumps(px.to_dict(), default=str).encode()
    checksum = hashlib.sha256(payload).hexdigest()
    key = f"{prefix}/extract.json"
    object_store.put_bytes(key, payload, "application/json")
    crop_keys: dict[int, str] = {}
    for i, png in crops.items():
        ck = f"{prefix}/fig{i}.png"
        object_store.put_bytes(ck, png, "image/png")
        crop_keys[i] = ck

    s = get_settings()
    label = doc_label(ctx["original_filename"])
    heading = chunker.page_heading([{"text": b.text} for b in px.blocks])
    base_ctx = f"[{label} | page {page_no}" + (f" | {heading}" if heading else "") + "]"
    chunk_ctx: dict[str, str] = {}

    with get_conn() as conn:
        page = one(
            conn,
            """INSERT INTO pages (version_id, page_no, width, height, rotation, has_native_text, ocr_confidence, status, is_scanned, warnings)
               VALUES (%s,%s,%s,%s,%s,%s,%s,'extracted',%s,%s)
               ON CONFLICT (version_id, page_no) DO UPDATE SET width=EXCLUDED.width, height=EXCLUDED.height, rotation=EXCLUDED.rotation,
                    has_native_text=EXCLUDED.has_native_text, ocr_confidence=EXCLUDED.ocr_confidence, status='extracted',
                    is_scanned=EXCLUDED.is_scanned, warnings=EXCLUDED.warnings
               RETURNING id""",
            (ctx["version_id"], page_no, px.width, px.height, px.rotation, not px.is_scanned, px.ocr_confidence, px.is_scanned, list(px.warnings)),
        )
        page_id = page["id"]
        _clear_page(conn, page_id)

        block_rows, chunk_rows, table_rows, cell_rows = [], [], [], []
        order = 0
        seq = 0

        def add_chunk(block_id, text, kind, bbox, context):
            nonlocal seq
            cid = new_id()
            chunk_ctx[str(cid)] = context
            h = hashlib.sha256((context + "\n" + text).encode()).hexdigest()
            chunk_rows.append((cid, block_id, text, ctx["version_id"], page_no, kind, jsonb(bbox), seq, h, len(text) // 4))
            seq += 1

        for b in px.blocks:
            bid = new_id()
            block_rows.append((bid, page_id, b.type, jsonb(b.bbox), b.text, b.confidence, "native" if b.type == "text" else "tesseract", b.warnings, order))
            order += 1
            if len(b.text) >= chunker.MIN_CHARS:
                for part in chunker.split_text(b.text):
                    add_chunk(bid, part, "text", b.bbox, base_ctx)

        for t in px.tables:
            bid, tid = new_id(), new_id()
            block_rows.append((bid, page_id, "table", jsonb(t.bbox), t.markdown, t.confidence, t.source, t.warnings, order))
            order += 1
            scale_name, _ = scale_from_text(t.unit_hint)
            logical = f"{ctx['version_id']}:p{page_no}:t{len(table_rows)}"
            ncols = max((len(r) for r in t.grid), default=0)
            table_rows.append((tid, bid, logical, len(t.grid), ncols, t.title, t.unit_hint, t.header_rows, t.markdown, t.warnings))
            col_headers = []
            for ci in range(ncols):
                col_headers.append(" ".join(x for x in (t.grid[h][ci] if ci < len(t.grid[h]) else "" for h in range(t.header_rows)) if x).strip())
            for ri, row in enumerate(t.grid):
                is_hdr = ri < t.header_rows
                row_label = row[0] if row else None
                for ci in range(ncols):
                    raw = row[ci] if ci < len(row) else ""
                    if not raw and not is_hdr:
                        continue
                    pc = parse_cell(raw) if (ci > 0 and not is_hdr) else None
                    cb = t.cell_bboxes[ri][ci] if ri < len(t.cell_bboxes) and ci < len(t.cell_bboxes[ri]) else None
                    has_num = bool(pc and pc.numeric is not None)
                    cell_rows.append((
                        new_id(), tid, ri, ci, col_headers[ci] or None, raw, pc.numeric if has_num else None,
                        (scale_name or pc.unit) if has_num else None, pc.currency if pc else None,
                        jsonb(cb or t.bbox), row_label if ci > 0 else None, is_hdr,
                    ))
            tctx = f"[{label} | page {page_no} | table: {t.title or heading or 'untitled'}]"
            for part in chunker.table_chunks(t.grid, t.header_rows, t.title, t.unit_hint, tctx):
                add_chunk(bid, part, "table", t.bbox, tctx)

        figure_count = 0
        for i, f in enumerate(px.figures):
            bid = new_id()
            fw = list(f.warnings)
            if i not in crop_keys:
                fw.append("figure crop unavailable")
            block_rows.append((bid, page_id, "figure", jsonb(f.bbox), f.caption or "", None, f"{f.kind}|{crop_keys.get(i, '')}", fw, order))
            order += 1
            figure_count += 1
            if f.caption:
                add_chunk(bid, f.caption, "figure", f.bbox, f"[{label} | page {page_no} | figure]")

        execute_values(conn, "INSERT INTO blocks (id,page_id,block_type,bbox,raw_content,confidence,parser_version,warnings,order_in_page) VALUES %s", block_rows)
        execute_values(conn, "INSERT INTO tables_extracted (id,block_id,logical_table_id,row_count,col_count,title,unit_hint,header_rows,markdown,warnings) VALUES %s", table_rows)
        execute_values(conn, "INSERT INTO table_cells (id,table_id,row_idx,col_idx,header_text,raw_value,numeric_value,unit,currency,bbox,row_label,is_header) VALUES %s", cell_rows)
        execute_values(conn, "INSERT INTO chunks (id,block_id,text,version_id,page_no,kind,bbox,seq,content_hash,token_count) VALUES %s", chunk_rows)
        object_store.put_bytes(f"{prefix}/chunk_context.json", json.dumps(chunk_ctx).encode(), "application/json")

        if figure_count and s.describe_figures:
            ensure_checkpoint(conn, ctx["job_id"], page_no, "figure", ctx["pipeline_version"])
        ensure_checkpoint(conn, ctx["job_id"], page_no, "embed", ctx["pipeline_version"])
        execute(
            conn,
            """UPDATE job_checkpoints SET state='succeeded', artifact_key=%s, artifact_checksum=%s, error_code=NULL, error_detail=NULL,
                      lease_owner=NULL, updated_at=now() WHERE id=%s""",
            (key, checksum, cp["id"]),
        )


def _chunk_contexts(ctx: dict, page_no: int) -> dict[str, str]:
    try:
        return json.loads(object_store.get_bytes(f"{artifact_prefix(ctx, page_no)}/chunk_context.json"))
    except Exception:
        return {}


# ---------------------------------------------------------------- stage: figure
def stage_figure(ctx: dict, page_no: int, cp: dict) -> None:
    gw = get_gateway()
    label = doc_label(ctx["original_filename"])
    with get_conn() as conn:
        figs = query(
            conn,
            """SELECT b.id, b.raw_content, b.parser_version, b.bbox,
                      EXISTS (SELECT 1 FROM chunks c WHERE c.block_id=b.id AND c.text LIKE 'Figure description:%%') AS described
               FROM blocks b JOIN pages p ON p.id=b.page_id
               WHERE p.version_id=%s AND p.page_no=%s AND b.block_type='figure' ORDER BY b.order_in_page""",
            (ctx["version_id"], page_no),
        )
    s = get_settings()
    if not s.describe_figures:
        figs = []
    by_size = sorted(figs, key=lambda f: -((f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1])) if f["bbox"] else 0)
    allowed = {f["id"] for f in by_size[: s.max_figure_descriptions_per_page]}
    for f in figs:
        if f["described"]:
            continue
        if f["id"] not in allowed:
            with get_conn() as conn:
                execute(conn, "UPDATE blocks SET warnings = warnings || %s WHERE id=%s AND NOT (%s = ANY(warnings))",
                        (["figure not described: per-page limit"], f["id"], "figure not described: per-page limit"))
            continue
        crop_key = (f["parser_version"] or "").split("|", 1)[-1]
        if not crop_key:
            continue
        maybe_fault(ctx["job_id"], "figure", page_no)
        try:
            desc = gw.describe_image(object_store.get_bytes(crop_key), f["raw_content"] or "").strip()
        except PermanentError as e:
            with get_conn() as conn:
                execute(conn, "UPDATE blocks SET warnings = warnings || %s WHERE id=%s", ([f"figure not described: {e.code}"], f["id"]))
            continue
        if not desc:
            continue
        text = f"Figure description: {desc}"
        fctx = f"[{label} | page {page_no} | figure]"
        cid = new_id()
        contexts = _chunk_contexts(ctx, page_no)
        contexts[str(cid)] = fctx
        object_store.put_bytes(f"{artifact_prefix(ctx, page_no)}/chunk_context.json", json.dumps(contexts).encode(), "application/json")
        with get_conn() as conn:
            execute(conn, "DELETE FROM chunks WHERE block_id=%s", (f["id"],))
            execute(
                conn,
                "INSERT INTO chunks (id,block_id,text,version_id,page_no,kind,bbox,seq,content_hash,token_count) VALUES (%s,%s,%s,%s,%s,'figure',%s,9000,%s,%s)",
                (cid, f["id"], text, ctx["version_id"], page_no, jsonb(f["bbox"]), hashlib.sha256((fctx + "\n" + text).encode()).hexdigest(), len(text) // 4),
            )
    with get_conn() as conn:
        execute(conn, "UPDATE job_checkpoints SET state='succeeded', error_code=NULL, error_detail=NULL, lease_owner=NULL, updated_at=now() WHERE id=%s", (cp["id"],))


# ---------------------------------------------------------------- stage: embed
def stage_embed(ctx: dict, page_no: int, cp: dict) -> None:
    s = get_settings()
    gw = get_gateway()
    contexts = _chunk_contexts(ctx, page_no)
    model_rev = s.embedding_model if s.embedding_provider != "hash" else "hash"
    pre = "ctx1"
    with get_conn() as conn:
        chunks = query(
            conn,
            """SELECT c.id, c.text, c.kind, c.content_hash FROM chunks c
               WHERE c.version_id=%s AND c.page_no=%s
                 AND NOT EXISTS (SELECT 1 FROM chunk_embeddings ce JOIN embedding_registry er ON er.id=ce.embedding_id
                                 WHERE ce.chunk_id=c.id AND er.model_revision=%s AND er.preprocessing_version=%s) ORDER BY c.seq""",
            (ctx["version_id"], page_no, model_rev, pre),
        )
        hashes = [c["content_hash"] for c in chunks]
        reg = {
            r["content_hash"]: r
            for r in query(
                conn,
                """SELECT * FROM embedding_registry WHERE tenant_id=%s AND model_revision=%s AND preprocessing_version=%s
                   AND content_hash = ANY(%s) AND status='indexed'""",
                (ctx["tenant_id"], model_rev, pre, hashes),
            )
        } if hashes else {}

    if not chunks:
        _finish_embed(ctx, page_no, cp)
        return
    maybe_fault(ctx["job_id"], "embed", page_no)

    # Reuse vectors that already exist for identical content + model; compute the rest.
    existing: dict[str, list[float]] = {}
    by_kind: dict[str, list[str]] = {}
    for c in chunks:
        r = reg.get(c["content_hash"])
        if r:
            by_kind.setdefault(c["kind"], []).append(r["vector_id"])
    for kind, vids in by_kind.items():
        existing.update(vector_store.get_embeddings(kind, list(set(vids))))
    vectors: dict[str, list[float]] = {}
    reused: set[str] = set()
    todo = []
    for c in chunks:
        r = reg.get(c["content_hash"])
        if r and r["vector_id"] in existing:
            vectors[str(c["id"])] = existing[r["vector_id"]]
            reused.add(str(c["id"]))
        else:
            todo.append(c)
    if todo:
        texts = [f"{contexts.get(str(c['id']), '')}\n{c['text']}".strip() for c in todo]
        for c, e in zip(todo, gw.embed(texts, "RETRIEVAL_DOCUMENT")):
            vectors[str(c["id"])] = e

    # Cross-store protocol: PENDING registry row -> Chroma upsert -> INDEXED + mapping + checkpoint (one tx).
    with get_conn() as conn:
        for c in todo:
            execute(
                conn,
                """INSERT INTO embedding_registry (tenant_id, content_hash, model_revision, preprocessing_version, dimension, collection, vector_id, status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,'pending')
                   ON CONFLICT (tenant_id, content_hash, model_revision, preprocessing_version)
                   DO UPDATE SET vector_id=EXCLUDED.vector_id, collection=EXCLUDED.collection, status='pending'""",
                (ctx["tenant_id"], c["content_hash"], model_rev, pre, s.embedding_dim, vector_store.collection_name(c["kind"]), str(c["id"])),
            )
    meta = {"version_id": str(ctx["version_id"]), "document_id": str(ctx["document_id"]), "tenant_id": str(ctx["tenant_id"]), "page_no": page_no}
    for kind in vector_store.KINDS:
        ks = [c for c in chunks if c["kind"] == kind]
        vector_store.upsert(kind, [str(c["id"]) for c in ks], [vectors[str(c["id"])] for c in ks], [{**meta, "kind": kind} for _ in ks])

    with get_conn() as conn:
        for c in chunks:
            if str(c["id"]) in reused:
                row = one(conn, """UPDATE embedding_registry SET reuse_count=reuse_count+1 WHERE tenant_id=%s AND content_hash=%s
                                   AND model_revision=%s AND preprocessing_version=%s RETURNING id""",
                          (ctx["tenant_id"], c["content_hash"], model_rev, pre))
            else:
                row = one(conn, """UPDATE embedding_registry SET status='indexed' WHERE tenant_id=%s AND content_hash=%s
                                   AND model_revision=%s AND preprocessing_version=%s RETURNING id""",
                          (ctx["tenant_id"], c["content_hash"], model_rev, pre))
            execute(conn, "INSERT INTO chunk_embeddings (chunk_id, embedding_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (c["id"], row["id"]))
        _finish_embed(ctx, page_no, cp, conn)


def _finish_embed(ctx, page_no, cp, conn=None) -> None:
    """Marks the page indexed. Runs inside the caller's transaction when `conn` is given, so it must not open another
    connection that touches the same rows (that deadlocks against the uncommitted transaction)."""

    def run(cn):
        execute(cn, "UPDATE pages SET status='indexed' WHERE version_id=%s AND page_no=%s", (ctx["version_id"], page_no))
        execute(cn, "UPDATE job_checkpoints SET state='succeeded', error_code=NULL, error_detail=NULL, lease_owner=NULL, updated_at=now() WHERE id=%s", (cp["id"],))

    if conn is not None:
        run(conn)
    else:
        with get_conn() as cn:
            run(cn)


STAGE_FUNCS = {"extract": stage_extract, "figure": stage_figure, "embed": stage_embed}


# ---------------------------------------------------------------- page driver
class StageRetry(Exception):
    def __init__(self, delay: float):
        super().__init__(f"retry in {delay:.0f}s")
        self.delay = delay


DEFER_WARNING = "semantic index deferred (embedding quota exhausted): keyword search only until vectors are backfilled"


def _defer_embedding(ctx: dict, page_no: int, err: TransientError, delay: float) -> None:
    """The embedding provider wants a long wait. Keep the page searchable by full text, say so, and retry later."""
    job_id, pv = ctx["job_id"], ctx["pipeline_version"]
    with get_conn() as conn:
        execute(
            conn,
            """UPDATE job_checkpoints SET state='retry_wait', error_code='embed_deferred', error_detail=%s, lease_owner=NULL,
                      lease_expires_at=now()+(%s||' seconds')::interval, updated_at=now()
               WHERE job_id=%s AND page_no=%s AND stage='embed' AND pipeline_version=%s""",
            (str(err)[:500], int(delay), job_id, page_no, pv),
        )
        execute(
            conn,
            """UPDATE pages SET status='indexed',
                      warnings = CASE WHEN %s = ANY(warnings) THEN warnings ELSE warnings || %s::text END
               WHERE version_id=%s AND page_no=%s""",
            (DEFER_WARNING, DEFER_WARNING, ctx["version_id"], page_no),
        )
    logger.warning("embedding deferred: job=%s page=%s wait=%ss", job_id, page_no, int(delay))


def _clear_deferred(ctx: dict, page_no: int) -> None:
    """Vectors for a deferred page were backfilled: drop its warning and, if nothing else is deferred, the document-level one."""
    with get_conn() as conn:
        execute(conn, "UPDATE pages SET warnings = array_remove(warnings, %s) WHERE version_id=%s AND page_no=%s", (DEFER_WARNING, ctx["version_id"], page_no))
        left = one(conn, "SELECT count(*) n FROM job_checkpoints WHERE job_id=%s AND stage='embed' AND error_code='embed_deferred'", (ctx["job_id"],))["n"]
        if left:
            return
        doc = one(conn, "SELECT status, warnings FROM documents WHERE id=%s", (ctx["document_id"],))
        if not doc:
            return
        warns = [w for w in (doc["warnings"] or []) if w.get("type") != "semantic_index_deferred"]
        only_deferred_left = not warns
        execute(conn, "UPDATE documents SET warnings=%s, status=%s, updated_at=now() WHERE id=%s",
                (jsonb(warns), "ready" if (only_deferred_left and doc["status"] == "ready_with_warnings") else doc["status"], ctx["document_id"]))
        if only_deferred_left:
            execute(conn, "UPDATE jobs SET status='ready', updated_at=now() WHERE id=%s AND status='ready_with_warnings'", (ctx["job_id"],))


def run_page(job_id, page_no: int) -> None:
    """Runs the pending stages of one page. Raises StageRetry(delay) when a transient failure should be retried."""
    s = get_settings()
    ctx = job_context(job_id)
    pv = ctx["pipeline_version"]
    for stage in STAGES:
        with get_conn() as conn:
            row = one(conn, "SELECT state FROM job_checkpoints WHERE job_id=%s AND page_no=%s AND stage=%s AND pipeline_version=%s", (job_id, page_no, stage, pv))
            if not row and stage == "extract":
                ensure_checkpoint(conn, job_id, page_no, "extract", pv)
        if not row and stage != "extract":
            continue
        if row and row["state"] in TERMINAL:
            if stage == "extract" and row["state"] == "failed":
                return
            continue
        cp = acquire(job_id, page_no, stage, pv)
        if not cp:
            return  # leased by another worker, or the retry timer has not elapsed yet
        t_stage = time.perf_counter()
        log(logger, "stage started", stage=stage, page=page_no, attempt=cp["attempt"], doc=ctx["original_filename"])
        try:
            STAGE_FUNCS[stage](ctx, page_no, cp)
            log(logger, "stage succeeded", stage=stage, page=page_no, attempt=cp["attempt"], duration_ms=int((time.perf_counter() - t_stage) * 1000))
            if stage == "embed" and cp.get("error_code") == "embed_deferred":
                _clear_deferred(ctx, page_no)  # after the stage's transaction has committed
        except TransientError as e:
            deferrable = stage == "embed" and (e.retry_after or 0) > s.embed_defer_after_s
            if cp["attempt"] >= s.max_attempts and not deferrable:
                mark_failed(job_id, page_no, stage, pv, e.code, f"retries exhausted: {e}", cp["attempt"])
                logger.error("stage failed permanently: job=%s page=%s stage=%s", job_id, page_no, stage)
                if stage == "extract":
                    _flag_unparseable(ctx, page_no, str(e))
                    return
                continue
            delay = backoff_seconds(cp["attempt"], e.retry_after)
            log(logger, "stage transient failure", level=logging.WARNING, stage=stage, page=page_no, attempt=cp["attempt"], code=e.code,
                retry_after=e.retry_after, backoff_s=round(delay), error=str(e)[:200], duration_ms=int((time.perf_counter() - t_stage) * 1000))
            if stage == "embed" and delay > s.embed_defer_after_s:
                _defer_embedding(ctx, page_no, e, delay)
                return
            if cp["attempt"] >= s.max_attempts:
                mark_failed(job_id, page_no, stage, pv, e.code, f"retries exhausted: {e}", cp["attempt"])
                logger.error("stage failed permanently: job=%s page=%s stage=%s", job_id, page_no, stage)
                continue
            mark_retry(job_id, page_no, stage, pv, e, delay)
            raise StageRetry(delay)
        except PermanentError as e:
            mark_failed(job_id, page_no, stage, pv, e.code, str(e), cp["attempt"])
            if stage == "extract":
                _flag_unparseable(ctx, page_no, str(e))
                return
        except Exception as e:  # unexpected: never silently drop the page
            logger.exception("unexpected stage error")
            mark_failed(job_id, page_no, stage, pv, "unexpected", f"{type(e).__name__}: {e}", cp["attempt"])
            if stage == "extract":
                _flag_unparseable(ctx, page_no, f"{type(e).__name__}: {e}")
                return


def _flag_unparseable(ctx, page_no: int, reason: str) -> None:
    with get_conn() as conn:
        execute(
            conn,
            """INSERT INTO pages (version_id, page_no, status, warnings) VALUES (%s,%s,'unparseable',%s)
               ON CONFLICT (version_id, page_no) DO UPDATE SET status='unparseable', warnings=EXCLUDED.warnings""",
            (ctx["version_id"], page_no, [f"page could not be processed: {reason[:200]}"]),
        )


# ---------------------------------------------------------------- start / finalize
def start_job(job_id) -> list[int]:
    """Create page checkpoints and return the pages that still need work."""
    ctx = job_context(job_id)
    pv = ctx["pipeline_version"]
    n = ctx["page_count"]
    with get_conn() as conn:
        execute(conn, "UPDATE jobs SET status='running', updated_at=now() WHERE id=%s AND status IN ('queued','failed')", (job_id,))
        execute(conn, "UPDATE documents SET status='running', updated_at=now() WHERE id=%s AND status IN ('queued','failed')", (ctx["document_id"],))
        execute_values(conn, "INSERT INTO job_checkpoints (job_id,page_no,stage,pipeline_version,state) VALUES %s ON CONFLICT DO NOTHING",
                       [(job_id, p, "extract", pv, "pending") for p in range(1, n + 1)])
    return pending_pages(job_id)


def pending_pages(job_id) -> list[int]:
    with get_conn() as conn:
        rows = query(conn, """SELECT DISTINCT page_no FROM job_checkpoints WHERE job_id=%s AND page_no>0
                              AND state IN ('pending','retry_wait','running') ORDER BY page_no""", (job_id,))
    return [r["page_no"] for r in rows]


def maybe_finalize(job_id) -> bool:
    with get_conn() as conn:
        execute(conn, "SELECT pg_advisory_xact_lock(hashtext(%s))", (f"finalize:{job_id}",))
        job = one(conn, "SELECT status FROM jobs WHERE id=%s", (job_id,))
        if not job or job["status"] in ("ready", "ready_with_warnings", "cancelled"):
            return False
        open_n = one(conn, "SELECT count(*) n FROM job_checkpoints WHERE job_id=%s AND page_no>0 AND state IN ('pending','running','retry_wait') AND NOT (stage='embed' AND error_code IS NOT DISTINCT FROM 'embed_deferred')", (job_id,))["n"]
        if open_n:
            return False
    finalize_job(job_id)
    return True


def reconcile_tables(conn, version_id) -> int:
    """Link tables that continue across a page break; flag the inference as uncertain."""
    pages = query(conn, "SELECT page_no, height FROM pages WHERE version_id=%s", (version_id,))
    h = {p["page_no"]: float(p["height"] or 792) for p in pages}
    tabs = query(
        conn,
        """SELECT t.id, t.logical_table_id, t.col_count, t.header_rows, b.bbox, p.page_no
           FROM tables_extracted t JOIN blocks b ON b.id=t.block_id JOIN pages p ON p.id=b.page_id
           WHERE p.version_id=%s ORDER BY p.page_no, (b.bbox->>1)::float""",
        (version_id,),
    )
    by_page: dict[int, list[dict]] = {}
    for t in tabs:
        by_page.setdefault(t["page_no"], []).append(t)
    linked = 0
    for pno, ts in by_page.items():
        nxt = by_page.get(pno + 1)
        if not nxt:
            continue
        last, first = ts[-1], nxt[0]
        if last["bbox"][3] < 0.78 * h.get(pno, 792) or first["bbox"][1] > 0.22 * h.get(pno + 1, 792):
            continue
        if last["col_count"] != first["col_count"]:
            continue
        execute(conn, "UPDATE tables_extracted SET logical_table_id=%s, continuation_of=%s, warnings = warnings || %s WHERE id=%s",
                (last["logical_table_id"], last["id"], ["continuation of previous page inferred from layout (uncertain)"], first["id"]))
        execute(conn, "UPDATE tables_extracted SET warnings = warnings || %s WHERE id=%s", (["continues on next page (inferred)"], last["id"]))
        if first["header_rows"] == 0:
            heads = query(conn, "SELECT DISTINCT ON (col_idx) col_idx, header_text FROM table_cells WHERE table_id=%s AND header_text IS NOT NULL ORDER BY col_idx, row_idx", (last["id"],))
            for hr in heads:
                execute(conn, "UPDATE table_cells SET header_text=%s WHERE table_id=%s AND col_idx=%s AND is_header=false", (hr["header_text"], first["id"], hr["col_idx"]))
            execute(conn, "UPDATE tables_extracted SET warnings = warnings || %s WHERE id=%s", (["column headers inherited from previous page"], first["id"]))
        linked += 1
    return linked


def finalize_job(job_id) -> None:
    ctx = job_context(job_id)
    pv = ctx["pipeline_version"]
    s = get_settings()
    with get_conn() as conn:
        ensure_checkpoint(conn, job_id, 0, "reconcile", pv)
        linked = reconcile_tables(conn, ctx["version_id"])
        execute(conn, "UPDATE job_checkpoints SET state='succeeded', updated_at=now() WHERE job_id=%s AND page_no=0 AND stage='reconcile'", (job_id,))

        failed = query(conn, "SELECT page_no, stage, error_code, error_detail FROM job_checkpoints WHERE job_id=%s AND page_no>0 AND state='failed' ORDER BY page_no", (job_id,))
        total = ctx["page_count"]
        indexed = one(conn, "SELECT count(*) n FROM pages WHERE version_id=%s AND status='indexed'", (ctx["version_id"],))["n"]
        scanned = [r["page_no"] for r in query(conn, "SELECT page_no FROM pages WHERE version_id=%s AND is_scanned ORDER BY page_no", (ctx["version_id"],))]
        low_ocr = [r["page_no"] for r in query(conn, "SELECT page_no FROM pages WHERE version_id=%s AND ocr_confidence IS NOT NULL AND ocr_confidence < %s ORDER BY page_no", (ctx["version_id"], s.ocr_min_confidence))]
        # the deferral warning is reported once, as semantic_index_deferred, and cleared on backfill: not counted here too
        warn_pages = [r["page_no"] for r in query(conn, "SELECT page_no FROM pages WHERE version_id=%s AND cardinality(array_remove(warnings, %s))>0 ORDER BY page_no",
                                                     (ctx["version_id"], DEFER_WARNING))]
        tbl_warn = one(conn, """SELECT count(*) n FROM tables_extracted t JOIN blocks b ON b.id=t.block_id JOIN pages p ON p.id=b.page_id
                                WHERE p.version_id=%s AND cardinality(t.warnings)>0""", (ctx["version_id"],))["n"]
        undescribed = one(conn, """SELECT count(*) n FROM blocks b JOIN pages p ON p.id=b.page_id WHERE p.version_id=%s AND b.block_type='figure'
                                   AND NOT EXISTS (SELECT 1 FROM chunks c WHERE c.block_id=b.id AND c.text LIKE 'Figure description:%%')""", (ctx["version_id"],))["n"]
        warnings = []
        for f in failed:
            warnings.append({"type": "page_failed", "page": f["page_no"], "stage": f["stage"], "error": f"{f['error_code']}: {f['error_detail']}"})
        deferred = [r["page_no"] for r in query(conn, "SELECT page_no FROM job_checkpoints WHERE job_id=%s AND stage='embed' AND error_code='embed_deferred' ORDER BY page_no", (job_id,))]
        if deferred:
            warnings.append({"type": "semantic_index_deferred", "pages": deferred,
                             "note": "embedding quota exhausted: these pages are searchable by keywords only; vectors are backfilled automatically when quota returns"})
        if scanned:
            warnings.append({"type": "scanned_pages", "pages": scanned, "note": "text recovered by OCR; may contain recognition errors"})
        if low_ocr:
            warnings.append({"type": "low_ocr_confidence", "pages": low_ocr})
        if linked:
            warnings.append({"type": "table_continuation_inferred", "count": linked, "note": "tables spanning page breaks were joined by layout heuristics"})
        if tbl_warn:
            warnings.append({"type": "table_warnings", "count": tbl_warn})
        if undescribed:
            warnings.append({"type": "figures_without_description", "count": undescribed})
        if warn_pages:
            warnings.append({"type": "page_warnings", "pages": warn_pages[:200]})

        if failed:
            job_status = "failed"
            doc_status = "ready_with_warnings" if indexed > 0 else "failed"
            err = f"{len(failed)} stage(s) failed on pages {sorted({f['page_no'] for f in failed})[:20]}"
        else:
            job_status = "ready_with_warnings" if warnings else "ready"
            doc_status = job_status
            err = None
        execute(conn, "UPDATE jobs SET status=%s, error=%s, updated_at=now() WHERE id=%s", (job_status, err, job_id))
        execute(conn, "UPDATE documents SET status=%s, warnings=%s, updated_at=now() WHERE id=%s", (doc_status, jsonb(warnings), ctx["document_id"]))
        execute(conn, "INSERT INTO audit_log (tenant_id, action, target_type, target_id, detail) VALUES (%s,'job_finalized','job',%s,%s)",
                (ctx["tenant_id"], job_id, jsonb({"status": job_status, "failed": len(failed), "indexed_pages": indexed, "total": total})))
    log(logger, "job finalized", job_status=job_status, document_status=doc_status, indexed_pages=indexed, total_pages=total, failed_stages=len(failed), warnings=[w["type"] for w in warnings], doc=ctx["original_filename"])
