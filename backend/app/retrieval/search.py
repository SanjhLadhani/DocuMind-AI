"""Advanced retrieval: multi-query, hybrid (vector + full-text) search, per-document balancing, rank fusion,
LLM reranking and neighbour expansion. No model runs locally: embeddings and reranking use the provider gateway."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field

from app.cache.redis_client import cache
from app.core.config import get_settings
from app.core.errors import PermanentError, TransientError
from app.database.db import get_conn, one, query
from app.prompts import qa_prompts
from app.providers.gemini import get_gateway
from app.retrieval import vector_store

logger = logging.getLogger(__name__)
RRF_K = 60
STOP = set("a an and are as at be by for from has have how in is it its of on or that the their this to was were what which who with did does do than then vs versus compare compared between about over under".split())


@dataclass
class Candidate:
    chunk_id: str
    version_id: str
    document_id: str
    doc_name: str
    page_no: int
    kind: str
    text: str
    bbox: list
    block_id: str
    seq: int
    score: float = 0.0
    rerank: float | None = None
    role: str = "hit"  # hit | neighbor
    lists: set = field(default_factory=set)


def tokens(q: str) -> list[str]:
    seen, out = set(), []
    for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9&.\-]*", q.lower()):
        t = t.strip(".-")
        if len(t) < 2 or t in STOP or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


# Words that appear on nearly every page of a filing: they match everything and drown the real terms in keyword search.
GENERIC_TERMS = {"form", "10k", "10q", "inc", "corp", "corporation", "company", "annual", "report", "fiscal", "year", "years", "document", "filing"}
PROTECT_TOP = 3
MIN_TEXT_CHARS = 45  # shorter text chunks are page footers/headings; neighbour expansion supplies their context when needed


def scope_terms(scope: list[dict]) -> set[str]:
    """Company/file name words of the selected documents (the scope already restricts results to them)."""
    out: set[str] = set()
    for d in scope:
        out.update(t for t in re.split(r"[^a-z0-9]+", str(d.get("name", "")).lower()) if len(t) > 2 and not t.isdigit())
    return out


def _tsquery(q: str, drop: set[str] | None = None) -> str | None:
    drop = (drop or set()) | GENERIC_TERMS
    toks = [re.sub(r"[^a-z0-9]", "", t) for t in tokens(q)]
    toks = [t for t in toks if t and t not in drop]
    return " | ".join(toks[:24]) if toks else None


def rare_terms(q: str, versions: list[str], drop: set[str], max_terms: int = 4) -> list[str]:
    """The query words that are *distinctive* in the selected documents (appear in <= 1% of their chunks).
    Common words ('located', 'total', 'address') dilute a keyword match; the rare word ('headquarters') carries the intent."""
    toks = [re.sub(r"[^a-z0-9]", "", t) for t in tokens(q)]
    toks = list(dict.fromkeys(t for t in toks if t and t not in drop and t not in GENERIC_TERMS))
    if not toks:
        return []
    with get_conn() as conn:
        total = one(conn, "SELECT count(*) n FROM chunks WHERE version_id = ANY(%s::uuid[])", (versions,))["n"] or 1
        rows = query(
            conn,
            """SELECT t, (SELECT count(*) FROM chunks c WHERE c.version_id = ANY(%s::uuid[]) AND c.fts @@ to_tsquery('english', t)) AS df
               FROM unnest(%s::text[]) AS t""",
            (versions, toks),
        )
    cutoff = max(3, int(0.01 * total))
    rare = sorted((r for r in rows if 0 < r["df"] <= cutoff), key=lambda r: r["df"])
    return [r["t"] for r in rare[:max_terms]]


def embed_queries(queries: list[str]) -> list[list[float]]:
    s = get_settings()
    r = cache()
    out: list[list[float] | None] = []
    missing: list[tuple[int, str]] = []
    for i, q in enumerate(queries):
        key = "qemb:" + hashlib.sha256(f"{s.embedding_provider}|{s.embedding_model}|{s.embedding_dim}|{q}".encode()).hexdigest()
        try:
            hit = r.get(key)
        except Exception:
            hit = None
        if hit:
            out.append(json.loads(hit))
        else:
            out.append(None)
            missing.append((i, q))
    if missing:
        embs = get_gateway().embed([q for _, q in missing], "RETRIEVAL_QUERY")
        for (i, q), e in zip(missing, embs):
            out[i] = e
            key = "qemb:" + hashlib.sha256(f"{s.embedding_provider}|{s.embedding_model}|{s.embedding_dim}|{q}".encode()).hexdigest()
            try:
                r.setex(key, 3600, json.dumps(e))
            except Exception:
                pass
    return out  # type: ignore[return-value]


def _fetch(chunk_ids: list[str]) -> dict[str, Candidate]:
    if not chunk_ids:
        return {}
    with get_conn() as conn:
        rows = query(
            conn,
            """SELECT c.id, c.version_id, v.document_id, d.original_filename, c.page_no, c.kind, c.text, c.bbox, c.block_id, c.seq
               FROM chunks c JOIN document_versions v ON v.id=c.version_id JOIN documents d ON d.id=v.document_id
               WHERE c.id = ANY(%s::uuid[]) AND d.deleted_at IS NULL""",
            (chunk_ids,),
        )
    return {
        str(r["id"]): Candidate(str(r["id"]), str(r["version_id"]), str(r["document_id"]), r["original_filename"], r["page_no"],
                                r["kind"], r["text"], r["bbox"], str(r["block_id"]), r["seq"])
        for r in rows
    }


def hybrid_search(queries: list[str], scope: list[dict], numeric_bias: bool, per_doc: int = 20, trace: dict | None = None) -> list[Candidate]:
    """Returns fused candidates, at most `per_doc` per document so every selected document is represented."""
    if not scope or not queries:
        return []
    try:
        qvecs: list = embed_queries(queries)
    except (TransientError, PermanentError) as e:  # quota/outage of the embedding provider: keyword search still works
        logger.warning("query embedding unavailable, using keyword search only: %s", e)
        qvecs = [None] * len(queries)
        if trace is not None:
            trace["semantic_search"] = "unavailable"
    lexical_only = qvecs and qvecs[0] is None
    drop_terms = scope_terms(scope)
    versions = [str(d["version_id"]) for d in scope]
    fused: dict[str, float] = {}
    lists_of: dict[str, set] = {}

    protected: set[str] = set()  # best hits of any single list survive the per-document cut even if only one list found them

    def add(ranked: list[str], tag: str, weight: float = 1.0):
        protected.update(ranked[:PROTECT_TOP])
        for rank, cid in enumerate(ranked):
            fused[cid] = fused.get(cid, 0.0) + weight / (RRF_K + rank + 1)
            lists_of.setdefault(cid, set()).add(tag)

    n_by_kind = {"text": 14, "table": 10 if numeric_bias else 6, "figure": 3}
    per_doc_mode = len(scope) <= 8
    groups = [[v] for v in versions] if per_doc_mode else [versions]
    for qi, (q, qv) in enumerate(zip(queries, qvecs)):
        for grp in groups:
            if qv is None:
                break
            where = {"version_id": grp[0]} if len(grp) == 1 else {"version_id": {"$in": grp}}
            for kind, n in n_by_kind.items():
                try:
                    hits = vector_store.query(kind, qv, n if per_doc_mode else n * 3, where)
                except Exception as e:
                    logger.warning("vector query failed (%s): %s", kind, e)
                    continue
                add([h[0] for h in hits], f"vec:{kind}:{qi}", 1.15 if (kind == "table" and numeric_bias) else 1.0)
        ts = _tsquery(q, drop_terms)
        if ts:
            with get_conn() as conn:
                rows = query(
                    conn,
                    """SELECT id FROM (
                         SELECT c.id, ts_rank_cd(c.fts, to_tsquery('english', %s)) AS r,
                                row_number() OVER (PARTITION BY c.version_id ORDER BY ts_rank_cd(c.fts, to_tsquery('english', %s)) DESC) AS rn
                         FROM chunks c WHERE c.version_id = ANY(%s::uuid[]) AND c.fts @@ to_tsquery('english', %s)
                       ) x WHERE rn <= %s ORDER BY r DESC""",
                    (ts, ts, versions, ts, 30 if lexical_only else 12),
                )
            add([str(r["id"]) for r in rows], f"fts:{qi}", 0.9)
        rare = rare_terms(q, versions, drop_terms)
        if rare and " | ".join(rare) != ts:
            rts = " | ".join(rare)
            with get_conn() as conn:
                rrows = query(
                    conn,
                    """SELECT id FROM (
                         SELECT c.id, ts_rank_cd(c.fts, to_tsquery('english', %s)) AS r,
                                row_number() OVER (PARTITION BY c.version_id ORDER BY ts_rank_cd(c.fts, to_tsquery('english', %s)) DESC) AS rn
                         FROM chunks c WHERE c.version_id = ANY(%s::uuid[]) AND c.fts @@ to_tsquery('english', %s)
                       ) x WHERE rn <= 8 ORDER BY r DESC""",
                    (rts, rts, versions, rts),
                )
            add([str(r["id"]) for r in rrows], f"rare:{qi}", 1.1)

    cands = {cid: c for cid, c in _fetch(list(fused)).items() if not (c.kind == "text" and len(c.text.strip()) < MIN_TEXT_CHARS)}
    for cid, c in cands.items():
        c.score = fused[cid]
        c.lists = lists_of.get(cid, set())
    by_doc: dict[str, list[Candidate]] = {}
    for c in sorted(cands.values(), key=lambda x: -x.score):
        by_doc.setdefault(c.document_id, []).append(c)
    out: list[Candidate] = []
    for lst in by_doc.values():
        out.extend(lst[:per_doc])
        out.extend([c for c in lst[per_doc:] if c.chunk_id in protected][:8])
    out.sort(key=lambda x: -x.score)
    if trace is not None:
        trace["candidates"] = len(out)
        trace["fts_and_vector_overlap"] = sum(1 for c in out if any(t.startswith("vec") for t in c.lists) and any(t.startswith("fts") for t in c.lists))
    return out


def rerank(question: str, cands: list[Candidate], keep: int, min_per_doc: int = 2) -> list[Candidate]:
    """LLM listwise relevance scoring (0-3). Fails soft to the fused order."""
    if len(cands) <= 3:
        return cands
    pool = cands[:40]
    listing = []
    for i, c in enumerate(pool):
        snippet = c.text if c.kind != "table" else c.text[:700]
        listing.append(f"[{i}] ({c.doc_name} p.{c.page_no} {c.kind}) {snippet[:420]}")
    try:
        res = get_gateway().generate_json(qa_prompts.RERANK_SYSTEM, qa_prompts.rerank_prompt(question, "\n".join(listing)), "rerank", max_tokens=1500, list_key="scores")
        scores = {int(x["i"]): float(x["s"]) for x in (res.get("scores") or []) if isinstance(x, dict) and "i" in x and "s" in x}
    except (TransientError, PermanentError, ValueError, KeyError) as e:
        logger.warning("rerank failed, using fused order: %s", e)
        return cands[:keep]
    for i, c in enumerate(pool):
        c.rerank = scores.get(i)
    ranked = sorted(pool, key=lambda c: (-(c.rerank if c.rerank is not None else 1.0), -c.score))
    chosen = [c for c in ranked if (c.rerank is None or c.rerank >= 1)][:keep]
    # guarantee coverage of every document that has at least one plausible candidate
    have = {c.document_id for c in chosen}
    for c in ranked:
        if c.document_id not in have and (c.rerank is None or c.rerank >= 1):
            chosen.append(c)
            have.add(c.document_id)
    return chosen or ranked[:min(keep, 4)]


def expand_neighbors(chosen: list[Candidate], max_extra: int = 6) -> list[Candidate]:
    """Add the previous/next text chunk of the best text hits (continuation of a paragraph or its heading)."""
    have = {c.chunk_id for c in chosen}
    extra: list[str] = []  # chunk ids of neighbouring passages
    texts = [c for c in chosen if c.kind == "text"][:4]
    with get_conn() as conn:
        for c in texts:
            rows = query(
                conn,
                """SELECT id FROM chunks WHERE version_id=%s AND page_no=%s AND kind='text' AND seq IN (%s,%s) AND id<>%s""",
                (c.version_id, c.page_no, c.seq - 1, c.seq + 1, c.chunk_id),
            )
            for r in rows:
                cid = str(r["id"])
                if cid not in have and len(extra) < max_extra:
                    have.add(cid)
                    extra.append(cid)
    fetched = _fetch(extra)
    out = []
    for cid in extra:
        if cid in fetched:
            fetched[cid].role = "neighbor"
            out.append(fetched[cid])
    return chosen + out
