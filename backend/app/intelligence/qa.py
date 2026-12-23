"""Question answering pipeline:
authorize -> scope -> cache -> analyze/rewrite -> hybrid retrieve -> rerank -> evidence -> generate claims
-> verify (deterministic + entailment) -> one repair attempt -> stream only verified claims -> persist."""
from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Iterator

from app.cache.redis_client import cache
from app.core.config import get_settings
from app.core.errors import PermanentError, TransientError
from app.core.logging import log
from app.database.bootstrap import default_ids
from app.database.db import execute, get_conn, jsonb, new_id, one, query
from app.intelligence import verifier
from app.intelligence.context import build_evidence
from app.prompts import qa_prompts
from app.providers.gemini import get_gateway, set_usage_context
from app.retrieval import search

logger = logging.getLogger(__name__)
PROMPT_VERSION = "qa-v3"


def _sse(event: str, data: dict) -> dict:
    return {"event": event, "data": data}


def resolve_scope(doc_ids: list[uuid.UUID] | None) -> tuple[list[dict], list[dict]]:
    """Returns (queryable documents in scope, unavailable requested documents)."""
    tenant_id, _ = default_ids()
    with get_conn() as conn:
        rows = query(
            conn,
            """SELECT d.id, d.original_filename AS name, d.status, d.current_version_id AS version_id,
                      (SELECT count(DISTINCT page_no) FROM job_checkpoints c JOIN jobs j ON j.id=c.job_id
                       WHERE j.version_id=d.current_version_id AND c.state='failed' AND c.page_no>0) AS failed_pages
               FROM documents d WHERE d.tenant_id=%s AND d.deleted_at IS NULL AND (%s::uuid[] IS NULL OR d.id = ANY(%s::uuid[]))
               ORDER BY d.created_at""",
            (tenant_id, [str(x) for x in doc_ids] if doc_ids else None, [str(x) for x in doc_ids] if doc_ids else None),
        )
    ok = [r for r in rows if r["status"] in ("ready", "ready_with_warnings")]
    bad = [r for r in rows if r["status"] not in ("ready", "ready_with_warnings")]
    found = {str(r["id"]) for r in rows}
    missing = [{"id": str(x), "name": None, "status": "not_found"} for x in (doc_ids or []) if str(x) not in found]
    return ok[:12], [{"id": str(r["id"]), "name": r["name"], "status": r["status"]} for r in bad] + missing


def _history(session_id, limit: int = 4) -> str:
    if not session_id:
        return ""
    with get_conn() as conn:
        rows = query(conn, "SELECT role, content FROM chat_messages WHERE session_id=%s ORDER BY created_at DESC LIMIT %s", (session_id, limit))
    return "\n".join(f"{r['role']}: {r['content'][:500]}" for r in reversed(rows))


def analyze(question: str, history: str, scope: list[dict]) -> dict:
    try:
        r = get_gateway().generate_json(qa_prompts.ANALYZE_SYSTEM, qa_prompts.analyze_prompt(question, history, [d["name"] for d in scope]), "analyze", max_tokens=700)
        queries = [q for q in (r.get("queries") or []) if isinstance(q, str) and q.strip()][:4]
        standalone = str(r.get("standalone_question") or question).strip()
        queries = ([standalone] + [q for q in queries if q.lower() != standalone.lower()])[:4]  # the question itself is always searched
        return {"standalone": standalone, "type": str(r.get("type") or "narrative"), "queries": queries or [standalone],
                "needs_calc": bool(r.get("needs_calculation"))}
    except (TransientError, PermanentError) as e:
        logger.warning("analyze failed, using the raw question: %s", e)
        return {"standalone": question, "type": "narrative", "queries": [question], "needs_calc": False}


def _cache_key(tenant_id, scope, standalone: str) -> str:
    s = get_settings()
    raw = json.dumps([str(tenant_id), sorted(str(d["version_id"]) for d in scope), standalone.lower().strip(), PROMPT_VERSION, s.gemini_model, s.embedding_model])
    return "ans:" + hashlib.sha256(raw.encode()).hexdigest()


def _refusal_text(reason: str, unavailable: list[dict], scope: list[dict]) -> str:
    msg = "I can't answer this from the selected documents."
    if reason:
        msg += f" {reason.strip()}"
    partial = [d["name"] for d in scope if d.get("failed_pages")]
    if partial:
        msg += f" Note: some pages of {', '.join(partial)} failed to process, so the answer may be in pages I could not read."
    if unavailable:
        names = ", ".join(u["name"] or u["id"] for u in unavailable)
        msg += f" These documents were not available for search: {names}."
    return msg


def answer_stream(question: str, doc_ids: list[uuid.UUID] | None, session_id: uuid.UUID | None, fresh: bool = False) -> Iterator[dict]:
    """fresh=True skips the answer-cache read (a regenerate); the new answer still refreshes the cache."""
    s = get_settings()
    t0 = time.time()
    tenant_id, user_id = default_ids()
    question = question.strip()
    if not question:
        yield _sse("error", {"message": "question is empty"})
        return

    with get_conn() as conn:
        if session_id and not one(conn, "SELECT 1 x FROM chat_sessions WHERE id=%s AND user_id=%s", (session_id, user_id)):
            session_id = None
        if not session_id:
            session_id = new_id()
            execute(conn, "INSERT INTO chat_sessions (id, tenant_id, user_id, title, document_ids) VALUES (%s,%s,%s,%s,%s::uuid[])",
                    (session_id, tenant_id, user_id, question[:80], [str(x) for x in (doc_ids or [])]))
        user_msg = new_id()
        execute(conn, "INSERT INTO chat_messages (id, session_id, role, content) VALUES (%s,%s,'user',%s)", (user_msg, session_id, question))
    msg_id = new_id()
    set_usage_context(tenant_id=tenant_id, session_id=session_id, trace_id=str(msg_id), job_id=None, version_id=None)
    timings: dict[str, float] = {}

    def done(extra: dict) -> dict:
        with get_conn() as conn:
            u = one(conn, """SELECT coalesce(sum(tokens_in),0) tin, coalesce(sum(tokens_out),0) tout, count(*) calls,
                                    count(*) FILTER (WHERE status<>'ok') fails FROM usage_events WHERE trace_id=%s""", (str(msg_id),))
        log(logger, "question answered", question=question[:140], documents=len(doc_ids or []), latency_ms=int((time.time() - t0) * 1000),
            tokens_in=int(u["tin"]), tokens_out=int(u["tout"]), provider_calls=u["calls"], provider_failures=u["fails"],
            timings_ms={k: int(v * 1000) for k, v in timings.items()}, **{k: v for k, v in extra.items() if k in ("refused", "cached", "omitted_unverified_claims")})
        return {"session_id": str(session_id), "message_id": str(msg_id), "latency_ms": int((time.time() - t0) * 1000),
                "usage": {"tokens_in": int(u["tin"]), "tokens_out": int(u["tout"]), "provider_calls": u["calls"], "provider_failures": u["fails"]},
                "timings_ms": {k: int(v * 1000) for k, v in timings.items()}, **extra}

    def persist_refusal(text: str, meta: dict) -> None:
        with get_conn() as conn:
            execute(conn, "INSERT INTO chat_messages (id, session_id, role, content, refused, meta) VALUES (%s,%s,'assistant',%s,true,%s)",
                    (msg_id, session_id, text, jsonb(meta)))

    yield _sse("status", {"stage": "scoping", "session_id": str(session_id)})
    scope, unavailable = resolve_scope(doc_ids)
    if not scope:
        text = _refusal_text("No ready documents are selected." if not unavailable else "The selected documents are not ready or no longer exist.", unavailable, [])
        persist_refusal(text, {"reason": "no_scope"})
        yield _sse("refusal", {"message": text, "reason": "no_scope"})
        yield _sse("done", done({"refused": True}))
        return

    yield _sse("status", {"stage": "analyzing"})
    ts = time.time()
    an = analyze(question, _history(session_id, 4) if session_id else "", scope)
    timings["analyze"] = time.time() - ts

    ckey = _cache_key(tenant_id, scope, an["standalone"])
    try:
        hit = None if fresh else cache().get(ckey)
    except Exception:
        hit = None
    if hit:
        data = json.loads(hit)
        yield _sse("status", {"stage": "cache_hit"})
        yield from _emit_cached(data, msg_id, session_id, an, done)
        return

    yield _sse("status", {"stage": "retrieving", "queries": an["queries"], "type": an["type"]})
    ts = time.time()
    trace: dict = {}
    try:
        cands = search.hybrid_search(an["queries"], scope, numeric_bias=an["type"] in ("numeric", "cross_document") or an["needs_calc"], trace=trace)
        timings["retrieve"] = time.time() - ts
        if trace.get("semantic_search") == "unavailable":
            yield _sse("notice", {"message": "Semantic search is temporarily unavailable (provider quota); answering from keyword search, which may miss some passages."})
        yield _sse("status", {"stage": "reranking", "candidates": len(cands)})
        ts = time.time()
        top = search.rerank(an["standalone"], cands, keep=s.retrieval_top_k)
        top = search.expand_neighbors(top)
        timings["rerank"] = time.time() - ts
    except (TransientError, PermanentError) as e:
        yield _sse("error", {"message": f"retrieval failed: {e}", "retryable": isinstance(e, TransientError)})
        return
    evidence, amap = build_evidence(top)
    log(logger, "retrieval result", queries=an["queries"], qtype=an["type"], candidates=trace.get("candidates"), evidence_items=len(amap), evidence_chars=len(evidence),
        top=[{"p": c.page_no, "k": c.kind, "r": c.rerank, "d": c.doc_name[:12], "t": c.text[:50]} for c in top[:8]])
    if not amap:
        text = _refusal_text("No relevant passages were found in them.", unavailable, scope)
        persist_refusal(text, {"reason": "no_evidence", "queries": an["queries"]})
        yield _sse("refusal", {"message": text, "reason": "no_evidence"})
        yield _sse("done", done({"refused": True}))
        return

    verified: list[verifier.Claim] = []
    rejected_notes: list[str] = []
    refusal_reason = ""
    feedback = ""
    answerable = True
    try:
        for attempt in range(2):
            yield _sse("status", {"stage": "generating" if attempt == 0 else "repairing"})
            ts = time.time()
            gen = get_gateway().generate_json(qa_prompts.GENERATE_SYSTEM, qa_prompts.generate_prompt(an["standalone"], evidence, feedback), "generate", max_tokens=3000, list_key="claims")
            timings[f"generate{attempt}"] = time.time() - ts
            answerable = bool(gen.get("answerable", True))
            refusal_reason = str(gen.get("refusal_reason") or "")
            claims = verifier.parse_claims(gen.get("claims"))
            log(logger, "generation result", attempt=attempt, answerable=answerable, claims=len(claims), refusal_reason=refusal_reason[:200])
            if not answerable and not claims:
                break
            yield _sse("status", {"stage": "verifying", "claims": len(claims)})
            ts = time.time()
            for c in claims:
                if verifier.deterministic_check(c, amap, an["standalone"]):
                    c.status = "pending"
            verifier.entailment(claims, amap)
            timings[f"verify{attempt}"] = time.time() - ts
            new_ok = [c for c in claims if c.status == "verified"]
            bad = [c for c in claims if c.status != "verified"]
            verified.extend(new_ok)
            rejected_notes = [f"- \"{c.text}\" rejected: {c.reason}" for c in bad]
            log(logger, "verification result", attempt=attempt, claims=len(claims), verified=len(new_ok), rejected=len(bad),
                rejections=[{"claim": c.text[:160], "reason": c.reason, "sources": list(getattr(c, "sources", []) or [])} for c in bad][:5])
            if not bad or attempt == 1:
                break
            feedback = "\n".join(rejected_notes) + ("\nClaims already verified (do not repeat): " + "; ".join(v.rendered for v in verified) if verified else "")
    except TransientError as e:
        yield _sse("error", {"message": f"AI provider unavailable while answering ({e}). Nothing was shown because it could not be verified.", "retryable": True})
        return
    except PermanentError as e:
        yield _sse("error", {"message": str(e), "retryable": False})
        return

    if not verified:
        reason = refusal_reason or ("The retrieved passages did not support a verifiable answer." if rejected_notes else "The documents do not appear to contain this information.")
        text = _refusal_text(reason, unavailable, scope)
        persist_refusal(text, {"reason": "insufficient_evidence", "queries": an["queries"], "rejected": rejected_notes[:6], "trace": trace})
        yield _sse("refusal", {"message": text, "reason": "insufficient_evidence"})
        yield _sse("done", done({"refused": True}))
        return

    # Persist + stream verified claims with resolved citations.
    payload_claims = []
    with get_conn() as conn:
        content = " ".join(c.rendered for c in verified)
        execute(conn, "INSERT INTO chat_messages (id, session_id, role, content, refused, meta) VALUES (%s,%s,'assistant',%s,false,%s)",
                (msg_id, session_id, content, jsonb({"queries": an["queries"], "type": an["type"], "omitted": rejected_notes[:6], "trace": trace})))
        for pos, c in enumerate(verified):
            claim_id = new_id()
            execute(conn, "INSERT INTO claims (id, message_id, claim_text, status, formula, verification_reason, computed_value, position) VALUES (%s,%s,%s,'verified',%s,%s,%s,%s)",
                    (claim_id, msg_id, c.rendered, c.formula, c.reason, c.computed, pos))
            cites = []
            for a in c.sources:
                e = amap[a]
                ev_text = e["text"] if e["type"] == "chunk" else f"{e['row_label']} | {e['col_header']}: {e['raw']}"
                cid = new_id()
                execute(
                    conn,
                    """INSERT INTO citations (id, claim_id, document_version_id, page_no, block_id, table_cell_id, bbox, evidence_text, source_checksum)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (cid, claim_id, e["version_id"], e["page_no"], e["block_id"], e.get("cell_id"), jsonb(e["bbox"]), ev_text[:2000],
                     hashlib.sha256(ev_text.encode()).hexdigest()),
                )
                cites.append({"id": str(cid), "alias": a, "document_id": e["document_id"], "document_name": e["doc_name"], "page_no": e["page_no"],
                              "kind": "table_cell" if e["type"] == "cell" else e["kind"], "label": ev_text[:160], "bbox": e["bbox"],
                              "ocr": bool(e.get("ocr")), "ocr_confidence": e.get("ocr_confidence")})
            low = any(ct["ocr"] and (ct["ocr_confidence"] is None or ct["ocr_confidence"] < 85) for ct in cites)
            payload_claims.append({"index": pos, "text": c.rendered, "citations": cites, "formula": c.formula, "computed": c.computed,
                                   "low_confidence": low,
                                   "caution": "Based on OCR of a scanned page; verify against the page image." if low else None})
    for pc in payload_claims:
        yield _sse("claim", pc)
    omitted = len(rejected_notes)
    final_meta = {"refused": False, "omitted_unverified_claims": omitted}
    if omitted:
        yield _sse("notice", {"message": f"{omitted} statement(s) were left out because they could not be verified against the documents."})
    try:
        cache().setex(ckey, s.answer_cache_ttl, json.dumps({"claims": payload_claims, "omitted": omitted}))
    except Exception:
        pass
    yield _sse("done", done(final_meta))


def _emit_cached(data: dict, msg_id, session_id, an, done) -> Iterator[dict]:
    with get_conn() as conn:
        content = " ".join(c["text"] for c in data["claims"])
        execute(conn, "INSERT INTO chat_messages (id, session_id, role, content, refused, meta) VALUES (%s,%s,'assistant',%s,false,%s)",
                (msg_id, session_id, content, jsonb({"cached": True, "queries": an["queries"]})))
    for c in data["claims"]:
        yield _sse("claim", c)
    if data.get("omitted"):
        yield _sse("notice", {"message": f"{data['omitted']} statement(s) were left out because they could not be verified against the documents."})
    yield _sse("done", done({"refused": False, "cached": True}))
