# DocuMind AI - Architecture & Trade-offs

Status: implemented. Ingestion, hybrid retrieval, citation-verified Q&A, the React UI, monitoring and the evaluation
suite all run in the Docker stack. Section 9 lists the remaining limitations.

## 1. System overview

```
 Browser (React + PDF.js, :5173)
        |  REST + SSE
 FastAPI (:8000) ----------------- Postgres 16   documents, pages, blocks, tables, cells, chunks (+FTS),
        |                                        jobs, checkpoints, outbox, claims, citations, usage, audit
        | enqueue (outbox)          ChromaDB     vectors, one collection per kind and embedding model
        v                           MinIO        original PDFs, figure crops (immutable, checksummed)
 Redis broker --> Celery workers    Redis cache  answer cache, query-embedding cache, rate-limit counters
        ^                  |
 Celery beat (reconciler)  +--> Tesseract (OCR), PyMuPDF (extraction), MiniLM (local embeddings, ONNX)
                           +--> LLM router: chain of Gemini models -> chain of Groq models (per-model cooldowns)
```

| Concern | Choice | Why |
|---|---|---|
| Source of truth | PostgreSQL | exact table cells, transactions, FTS, audit |
| Vector index | ChromaDB (server mode) | simple, persistent, per-model collections |
| Object storage | MinIO (S3 API) | portable to S3/R2 without code changes |
| Queue | Celery + Redis (AOF, `noeviction`) | page-level fan-out, retries with countdown |
| Embeddings | MiniLM-L6-v2 via fastembed/ONNX, 384-d | no API quota, no PyTorch; Gemini/Groq are LLM-only |
| LLM | Gemini 3 Flash (preview), then Gemini 3.1 / 3.5 flash-lite, 3.6 Flash, then Groq gpt-oss-20b / 120b, Qwen | free-tier quotas are per model, so a chain multiplies capacity; failover is automatic |
| OCR | Tesseract + Gemini vision transcript | Tesseract keeps word boxes for precise highlights; the vision transcript recovers faint scans and table layouts (cites the whole page) |

## 2. Ingestion pipeline (async, resumable)

Upload -> validate (signature, size, page limit, encryption) -> SHA-256 -> dedup -> MinIO -> `jobs` + `outbox_events`
in one transaction -> API publishes `start_job` (the beat reconciler republishes any unpublished outbox row, so a
broker outage never loses an upload).

Per page the stages are `extract -> figure -> embed`, each a row in `job_checkpoints`
keyed by `(job, page, stage, pipeline_version)`; a doc-level `reconcile` stage joins tables across page breaks.

* **extract** (PyMuPDF): native text blocks; tables from a span/column detector (clustered rows, numeric columns,
  merged `$`/`)` cells, multi-line headers, title and unit hint such as "In millions"), plus ruled-table detection;
  figures from images and vector drawings. Scanned pages (little native text) go through Tesseract with per-word
  confidence, and also get a Gemini vision transcript (tables as Markdown) as a whole-page block, best effort: if the
  model is unavailable the page keeps its Tesseract text and records a warning. Boxes are PDF points, origin top-left, in the *displayed* orientation (page rotation applied), so they
  line up with PDF.js.
* **figure**: description of each figure by the vision LLM, stored as a chunk (capped per page).
* **embed**: contextual chunks (document + page + table title prepended) embedded locally. Vectors are reused through
  `embedding_registry` keyed by `(content_hash, model, preprocessing_version)`.

Page text/tables/chunks, the artifact in MinIO and the checkpoint are written so that a stage is either fully
recorded (one DB transaction after the artifact exists) or not at all; re-running a finished stage is a no-op.

### Failure handling

| Failure | Behaviour |
|---|---|
| Worker dies mid-stage | lease (`lease_expires_at`) expires; the reconciler requeues that page; only that stage re-runs |
| Transient provider error / 429 | `retry_wait` with exponential backoff + jitter, honouring Retry-After; max 6 attempts |
| Provider asks for a very long wait (daily quota) | page is marked indexed for keyword search with a warning, the document stays queryable, vectors are backfilled automatically when the timer is due |
| Permanent/exhausted failure | stage `failed`, row in `failed_task_registry`, page flagged; other pages stay queryable; document `ready_with_warnings` with `page_failed` |
| Broker down at upload | outbox row stays unpublished and is republished by the reconciler |
| Duplicate upload (any filename) | same `(tenant, hash, pipeline_version)`: attached/reused/resumed, never re-processed |
| Corrupt / encrypted / oversized PDF | rejected up front with a specific error code |
| Retry after failure | resets only failed/waiting stages; finished pages are untouched |

Nothing is dropped silently: every degradation ends as a document-level warning (`page_failed`, `scanned_pages`,
`low_ocr_confidence`, `semantic_index_deferred`, `figures_without_description`, `table_continuation_inferred`).

## 3. Retrieval (advanced RAG)

1. Resolve scope (selected documents or all queryable ones).
2. LLM query analysis: standalone rewrite, several sub-queries, question type (lookup / calculation / cross-document /
   narrative), whether a calculation is needed.
3. Hybrid search per document: vector search by kind (text, table, figure) + Postgres full-text (OR-tsquery),
   fused with Reciprocal Rank Fusion; at most N candidates per document so every selected document is represented.
   If the embedding model is unavailable the search degrades to keyword-only and tells the user.
4. LLM rerank (0-3 relevance), then neighbour expansion (adjacent blocks, heading above a table).
5. Evidence is built with stable aliases: `b#` for text blocks and `x#` for individual table cells (row label, column
   header, unit, scale, raw string, bbox).

Why hybrid: vector search alone misses exact numeric/table lookups; SQL alone misses narrative questions. Table cells
are stored as typed values (`Decimal`, scale, currency) in Postgres, so calculations never depend on LLM arithmetic.

## 4. Citation-verified answers

The generator returns JSON claims. Each claim lists the evidence aliases it relies on and, for numbers, an
**expression over cell aliases** (for example `(x3 - x7) / x7 * 100`) instead of a number it computed itself.

Verification, all before anything is streamed:

1. every cited alias exists and belongs to the scoped documents;
2. numbers quoted from a cell must equal the cell's value after scale normalisation;
3. computed values are evaluated by a safe AST calculator with `Decimal`, scale/unit checks, refusing to mix currency
   with percentages; the displayed number comes from the calculator, not the model;
4. an LLM entailment check (batched) confirms each narrative claim is supported by its cited text;
5. one repair attempt for rejected claims; if nothing verifiable remains the system **refuses** with a reason.

Only verified claims are sent over SSE (`status`, `claim`, `notice`, `refusal`, `error`, `done`). Citations carry
document, page, kind (text/table cell/figure), bbox and OCR confidence; claims based on low-confidence OCR are
flagged with a caution. The UI jumps to the page and highlights the bbox.

Calculated claims carry the calculator's formula (`a - b  [93736 - 88136]`). The UI parses it into the expression and
the substituted operands, and links each operand to the cited source whose value matches it, so the reader can check
every input of a computed number. A regenerate request (`fresh: true` on `/api/v1/chat/stream`) skips the answer-cache
read but still refreshes the cache with the new verified answer.

## 5. Rate limits, cost, monitoring

* Model router: every (provider, model) in the configured chain is tried in order, skipping models in cooldown. Cooldowns
  live in Redis, so the API and all workers share them, and their length follows what the provider said: 15 s for
  503/timeouts, the advertised wait for 429, at least 1 h for a daily quota, 24 h for a withdrawn model. A request too
  large for one model moves to the next without cooling it; Groq's strict-JSON rejections are retried in plain mode.
  When every model is cooling, callers get a `RateLimited` error carrying the soonest return time.
* Shared Redis sliding-window RPM/TPM limiter, 60 s client timeouts, per-request usage accounting in
  `usage_events` (purpose, model, tokens, latency, status) surfaced on the Insights page and `/api/v1/admin/usage`.
* Insights metrics are computed from recorded rows, never estimated. Question outcomes reconcile: every user message
  ends as an answered or refused assistant message, or has no stored reply (error or stopped). A failed model call
  counts as *recovered* when the same trace, chat session or ingestion job made a successful call for the same purpose
  within 10 minutes (a fallback model or a retry absorbed it), or the session still produced a reply; otherwise it is
  *unresolved*. Errors are grouped by cause (rate limit, provider overloaded, model withdrawn, invalid output,
  network, timeout, request too large). Pipeline checkpoints are reported per document scope, so leftovers of deleted
  documents are not mixed with the state of current ones.
* Embeddings are local, so ingestion cost is LLM calls for figures only; query cost is ~4 LLM calls
  (analyse, rerank, generate, verify), with an answer cache.
* Prometheus metrics at `/metrics`; `/health/live` and `/health/ready` (postgres, redis, object store, chroma, key).
* Logging: JSON to stdout plus rotating files in `logs/` (`<service>.jsonl`, `<service>.log`), each line with UTC and
  local millisecond timestamps, service, logger, and bound `job_id/page/stage/request_id`. Request, stage, job and
  question lifecycle events carry durations.

## 6. Security and tenancy

Single default tenant/user seeded at start; every query is tenant-scoped, so multi-tenancy is a configuration change.
Optional `X-API-Key` auth. Secrets live only in `.env` (git-ignored). Uploads are validated and never executed.

## 7. Scaling path

Stateless API and workers scale horizontally (`WORKER_CONCURRENCY`, more worker replicas). MinIO -> S3, Postgres ->
managed, Chroma -> hosted vector DB are connection-string changes. The page-level queue gives natural parallelism.

## 8. Trade-offs

* MiniLM is weaker than large hosted embedding models on dense financial tables; the full-text leg and reranker
  compensate, and the registry makes a model switch a one-call reindex (`POST /api/v1/admin/reindex`).
* Verified-only streaming adds latency (answers appear after verification) in exchange for never showing an
  unsupported claim.
* LLM rerank and verification cost extra calls; the cache and the per-document balancing bound that cost.
* Table detection is heuristic (no ML model): very irregular layouts can be mis-segmented; such tables carry warnings.

## 9. Known limitations

* Free-tier LLM quotas bound throughput; the system degrades (fallback model, keyword search) instead of failing.
* The frontend has no automated browser test suite; citation highlighting was verified manually in a headless browser.
