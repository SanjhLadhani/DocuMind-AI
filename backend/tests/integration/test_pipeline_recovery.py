"""Failure-recovery tests against the real stack (postgres, redis, minio, chroma).

They run the pipeline in-process (no Celery, no LLM): embeddings use the offline 'hash' provider, the PDFs contain no
images, so no API quota is used. Run inside the worker container:
    docker compose exec worker python -m pytest tests/integration -q -m integration
"""
from __future__ import annotations

import time
import uuid

import pymupdf
import pytest

pytestmark = pytest.mark.integration

PAGES = 4


def make_pdf(token: str, pages: int = PAGES) -> bytes:
    doc = pymupdf.open()
    for i in range(1, pages + 1):
        p = doc.new_page(width=612, height=792)
        p.insert_text((72, 90), f"Section {i} {token}. Management discusses results for the period in some detail here today.", fontsize=11)
        y = 140
        for label, a, b in [("Revenue", "1,000", "900"), ("Costs", "400", "380"), ("Profit", "600", "520"), ("Tax", "100", "90")]:
            p.insert_text((72, y), label, fontsize=10)
            p.insert_text((380, y), a, fontsize=10)
            p.insert_text((470, y), b, fontsize=10)
            y += 16
    return doc.tobytes()


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "hash")
    monkeypatch.setenv("MAX_ATTEMPTS", "3")
    from app.core import config

    config.get_settings.cache_clear()
    try:
        from app.database.db import get_conn

        with get_conn() as c:
            c.cursor().execute("select 1")
    except Exception as e:  # pragma: no cover
        pytest.skip(f"stack not reachable: {e}")
    import app.providers.gemini as g

    g._gateway = None
    yield
    config.get_settings.cache_clear()
    g._gateway = None


@pytest.fixture()
def upload(env):
    created = []

    def _upload(name="t.pdf", data=None):
        from app.database.db import execute, get_conn
        from app.ingestion import service

        data = data or make_pdf(uuid.uuid4().hex)
        res = service.register_upload(name, data)
        with get_conn() as conn:  # keep the real worker's outbox reconciler away from this job
            execute(conn, "UPDATE outbox_events SET published=true WHERE job_id=%s", (res["job_id"],))
        created.append(res["document_id"])
        return res, data

    yield _upload
    from app.api.routes_documents import delete_document

    for d in created:
        try:
            delete_document(d)
        except Exception:
            pass


def cps(job_id):
    from app.database.db import get_conn, query

    with get_conn() as c:
        return {(r["page_no"], r["stage"]): r for r in query(c, "SELECT * FROM job_checkpoints WHERE job_id=%s", (job_id,))}


def drive(job_id, rounds=12):
    """Runs all pages to completion like the workers would, making retry timers due immediately."""
    from app.database.db import execute, get_conn
    from app.ingestion import pipeline

    pages = pipeline.start_job(job_id)
    for _ in range(rounds):
        for p in pages:
            try:
                pipeline.run_page(job_id, p)
            except pipeline.StageRetry:
                pass
        with get_conn() as c:
            execute(c, "UPDATE job_checkpoints SET lease_expires_at=now() WHERE job_id=%s AND state='retry_wait' AND error_code<>'embed_deferred'", (job_id,))
        pages = pipeline.pending_pages(job_id)
        if not pages:
            break
    pipeline.maybe_finalize(job_id)


def doc_state(doc_id):
    from app.database.db import get_conn, one

    with get_conn() as c:
        return one(c, "SELECT status, warnings FROM documents WHERE id=%s", (doc_id,))


def test_transient_fault_resumes_only_the_failed_page_and_stage(upload, monkeypatch):
    monkeypatch.setenv("DEBUG_FAULTS", "embed:3:2")
    from app.core import config

    config.get_settings.cache_clear()
    res, _ = upload()
    drive(res["job_id"])
    c = cps(res["job_id"])
    assert all(c[(p, "extract")]["state"] == "succeeded" for p in range(1, PAGES + 1))
    assert all(c[(p, "extract")]["attempt"] == 1 for p in range(1, PAGES + 1)), "finished stages must not re-run"
    assert c[(3, "embed")]["attempt"] == 3 and c[(3, "embed")]["state"] == "succeeded"
    assert all(c[(p, "embed")]["attempt"] == 1 for p in (1, 2, 4))
    assert doc_state(res["document_id"])["status"] in ("ready", "ready_with_warnings")


def test_rerun_of_finished_pages_is_idempotent(upload):
    from app.database.db import get_conn, one
    from app.ingestion import pipeline

    res, _ = upload()
    drive(res["job_id"])

    def counts():
        with get_conn() as c:
            return one(c, """SELECT (SELECT count(*) FROM chunks ch JOIN document_versions v ON v.id=ch.version_id WHERE v.document_id=%s) chunks,
                                    (SELECT count(*) FROM blocks b JOIN pages p ON p.id=b.page_id JOIN document_versions v ON v.id=p.version_id WHERE v.document_id=%s) blocks""",
                       (res["document_id"], res["document_id"]))

    before = counts()
    for p in range(1, PAGES + 1):
        pipeline.run_page(res["job_id"], p)
    assert counts() == before and before["chunks"] > 0


def test_identical_bytes_under_two_names_are_deduplicated(upload):
    res1, data = upload("first.pdf")
    res2, _ = upload("second.pdf", data)
    assert res2["document_id"] == res1["document_id"] and res2["deduplicated"] is True
    assert res2["action"] in ("attached", "reused", "resume")
    from app.database.db import get_conn, one

    with get_conn() as c:
        assert one(c, "SELECT count(*) n FROM upload_aliases WHERE document_id=%s", (res1["document_id"],))["n"] == 2
        assert one(c, "SELECT count(*) n FROM jobs j JOIN document_versions v ON v.id=j.version_id WHERE v.document_id=%s", (res1["document_id"],))["n"] == 1


def test_corrupt_and_non_pdf_uploads_are_rejected_clearly(env):
    from app.core.errors import PermanentError
    from app.ingestion import service

    with pytest.raises(PermanentError) as e:
        service.register_upload("x.pdf", b"not a pdf at all")
    assert e.value.code == "bad_signature"
    with pytest.raises(PermanentError) as e:
        service.register_upload("x.pdf", b"%PDF-1.4\ngarbage")
    assert e.value.code in ("corrupt_pdf", "empty_pdf")


def test_lease_is_exclusive_and_recoverable_after_expiry(upload):
    from app.database.db import execute, get_conn
    from app.ingestion import pipeline

    res, _ = upload()
    pipeline.start_job(res["job_id"])
    pv = pipeline.job_context(res["job_id"])["pipeline_version"]
    first = pipeline.acquire(res["job_id"], 1, "extract", pv)
    assert first and first["state"] == "running"
    assert pipeline.acquire(res["job_id"], 1, "extract", pv) is None, "a live lease must block a second worker"
    with get_conn() as c:  # the worker died: its lease runs out
        execute(c, "UPDATE job_checkpoints SET lease_expires_at=now()-interval '1 second' WHERE id=%s", (first["id"],))
    again = pipeline.acquire(res["job_id"], 1, "extract", pv)
    assert again and again["attempt"] == first["attempt"] + 1


def test_permanent_failure_is_recorded_and_other_pages_stay_queryable(upload, monkeypatch):
    monkeypatch.setenv("DEBUG_FAULTS", "extract:2:99")
    from app.core import config

    config.get_settings.cache_clear()
    res, _ = upload()
    drive(res["job_id"])
    from app.database.db import get_conn, one

    c = cps(res["job_id"])
    assert c[(2, "extract")]["state"] == "failed"
    with get_conn() as conn:
        assert one(conn, "SELECT count(*) n FROM failed_task_registry WHERE job_id=%s AND resolved_at IS NULL", (res["job_id"],))["n"] >= 1
        job = one(conn, "SELECT status FROM jobs WHERE id=%s", (res["job_id"],))
    assert job["status"] == "failed"
    st = doc_state(res["document_id"])
    assert st["status"] == "ready_with_warnings", "good pages must remain queryable"
    assert any(w["type"] == "page_failed" and w["page"] == 2 for w in st["warnings"]), "the loss must be reported, never silent"


def test_retry_after_failure_redoes_only_what_failed(upload, monkeypatch):
    monkeypatch.setenv("DEBUG_FAULTS", "embed:2:99")
    from app.core import config

    config.get_settings.cache_clear()
    res, _ = upload()
    drive(res["job_id"])
    assert cps(res["job_id"])[(2, "embed")]["state"] == "failed"
    monkeypatch.setenv("DEBUG_FAULTS", "")
    config.get_settings.cache_clear()
    from app.workers import tasks

    monkeypatch.setattr(tasks, "requeue_pages", lambda job_id, pages: None)  # drive in-process instead of via the broker
    tasks.retry_job(res["job_id"])
    drive(res["job_id"])
    c = cps(res["job_id"])
    assert c[(2, "embed")]["state"] == "succeeded"
    assert all(c[(p, "extract")]["attempt"] == 1 for p in range(1, PAGES + 1))
    assert doc_state(res["document_id"])["status"] in ("ready", "ready_with_warnings")


def test_quota_exhaustion_defers_embedding_then_backfills(upload, monkeypatch):
    """A provider that says 'come back tomorrow' must not block the document: keyword-searchable now, vectors later."""
    from app.core.errors import RateLimited
    from app.database.db import execute, get_conn, one
    from app.ingestion import pipeline
    from app.providers import gemini

    gw = gemini.get_gateway()
    real = gw.embed

    def quota(*a, **k):
        raise RateLimited("quota exhausted", retry_after=86400)

    monkeypatch.setattr(gw, "embed", quota)
    res, _ = upload()
    drive(res["job_id"])
    st = doc_state(res["document_id"])
    assert st["status"] == "ready_with_warnings"
    assert any(w["type"] == "semantic_index_deferred" for w in st["warnings"])
    with get_conn() as c:
        assert one(c, "SELECT count(*) n FROM pages p JOIN document_versions v ON v.id=p.version_id WHERE v.document_id=%s AND p.status='indexed'", (res["document_id"],))["n"] == PAGES
        assert one(c, "SELECT count(*) n FROM chunks ch JOIN document_versions v ON v.id=ch.version_id WHERE v.document_id=%s AND ch.fts IS NOT NULL", (res["document_id"],))["n"] > 0

    monkeypatch.setattr(gw, "embed", real)  # quota is back
    with get_conn() as c:
        execute(c, "UPDATE job_checkpoints SET lease_expires_at=now() WHERE job_id=%s AND error_code='embed_deferred'", (res["job_id"],))
    for p in range(1, PAGES + 1):
        pipeline.run_page(res["job_id"], p)
    st = doc_state(res["document_id"])
    types = {w["type"] for w in (st["warnings"] or [])}
    assert "semantic_index_deferred" not in types
    # no stale page warning may survive the backfill; genuine extraction warnings (this fixture's header-less table) stay
    assert "page_warnings" not in types, st["warnings"]
    assert types <= {"table_warnings"}, st["warnings"]
    assert st["status"] == ("ready_with_warnings" if types else "ready")
    with get_conn() as c:
        assert one(c, "SELECT count(*) n FROM pages p JOIN document_versions v ON v.id=p.version_id WHERE v.document_id=%s AND %s = ANY(p.warnings)",
                   (res["document_id"], pipeline.DEFER_WARNING))["n"] == 0
    assert all(r["state"] == "succeeded" for k, r in cps(res["job_id"]).items() if k[1] == "embed")
