# DocuMind AI

Multi-modal document ETL and **citation-verified Q&A**. Upload PDFs (prose, tables, charts, scanned pages); DocuMind
extracts and indexes them asynchronously, then answers questions where **every claim cites document, page and exact
region**, numbers are computed in code, and the system **refuses** when the evidence is insufficient.

* Design, recovery and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md)
* Implements Assignment 03: Multi-Modal Document ETL & Citation-Verified Q&A System

## Contents

1. [What you get](#what-you-get)
2. [Prerequisites](#prerequisites)
3. [Quick start with Docker](#quick-start-with-docker)
4. [URLs and ports](#urls-and-ports)
5. [Using the app](#using-the-app)
6. [Local Python environment (venv)](#local-python-environment-venv)
7. [Tests](#tests)
8. [Evaluation](#evaluation)
9. [Development mode](#development-mode)
10. [Logs and monitoring](#logs-and-monitoring)
11. [Configuration reference](#configuration-reference)
12. [Operations](#operations)
13. [Troubleshooting](#troubleshooting)
14. [Project layout](#project-layout)

## What you get

| Capability | How |
|---|---|
| Async, resumable ingestion | Celery workers, per-page `extract -> figure -> embed` checkpoints, leases, retries with backoff, outbox + reconciler |
| Native + scanned PDFs | PyMuPDF text/tables/figures, Tesseract OCR with word boxes and confidence, plus a Gemini vision transcript of every scanned page (tables as Markdown); table detector for financial statements |
| Hybrid retrieval | Postgres full-text + ChromaDB vectors (local MiniLM), RRF fusion, LLM rerank, neighbour expansion |
| Verified answers | Claims cite table cells/passages; numbers via a safe `Decimal` calculator; entailment check; refuse if unsupported |
| Enterprise UI | Documents table/grid with live progress, three resizable panels to Ask (sources, verified answers, PDF evidence with the cited region highlighted), Insights dashboard (outcomes, usage, performance, reliability); light and dark themes |
| Resilience | Model router over a chain of Gemini and Groq models with per-model cooldowns (shared in Redis), client timeouts, quota-aware deferral, keyword-only retrieval if embeddings fail |
| Observability | Structured timestamped logs, Prometheus `/metrics`, usage and cost tables, health endpoints |

## Prerequisites

| Need | Notes |
|---|---|
| **Docker Desktop** (Compose v2) | Required. Give it at least 6 GB RAM; about 8 GB of free disk for images |
| **Git** | To clone |
| **Gemini API key** | Free at <https://aistudio.google.com/apikey>. Used for LLM work only (query rewriting, rerank, answers, verification, figure descriptions) |
| Groq API key (optional) | Free at <https://console.groq.com>. Automatic fallback LLM when Gemini is rate limited |
| Python 3.11 + Tesseract (optional) | Only for running tests/evaluation outside Docker, see [venv](#local-python-environment-venv) |
| Node 20+ (optional) | Only for UI development without Docker |

Embeddings are computed **locally** with `all-MiniLM-L6-v2` (ONNX, about 90 MB, no GPU, no API quota). Gemini and Groq
are never used for embeddings.

## Quick start with Docker

```bash
# 1. Get the code
git clone git@github.com:SanjhLadhani/MyLearnings.git
cd "MyLearnings/DocuMind AI"

# 2. Create .env with random secrets (asks for your API keys; press Enter to skip any)
python scripts/make_env.py
#    -- or manually: copy .env.example to .env and fill in every empty value
#    -- never commit .env (it is git-ignored)

# 3. Build and start the backend stack (Postgres, Redis x2, MinIO, ChromaDB, API, worker, scheduler)
docker compose up -d --build

# 4. Start the web UI (compose "ui" profile)
docker compose --profile ui up -d --build --no-deps frontend

# 5. Check it is healthy
curl http://localhost:8000/health/ready
```

Expected: `{"status":"ok","checks":{"postgres":"ok","redis":"ok","object_store":"ok","chroma":"ok","gemini_key":"ok"}}`.
Open **<http://localhost:5173>**.

First-start notes:

* MinIO is **built from source** (`infrastructure/minio/Dockerfile`, Go) because the public images are unavailable in
  some regions; the first build takes several minutes.
* The MiniLM model (about 90 MB) downloads once into the `model-cache` volume the first time something is embedded.
* Database migrations run automatically on start (API and worker both apply `migrations/*.sql` under an advisory lock).
* LLM calls go through a model chain: `GEMINI_MODEL` (default `gemini-3-flash-preview`), then each of
  `GEMINI_MODEL_FALLBACKS`, then `GROQ_MODEL` and each of `GROQ_MODEL_FALLBACKS`. Free-tier limits are **per model**,
  so the chain multiplies capacity. A model that is rate limited, out of daily quota, overloaded or withdrawn is
  cooled down (15 s up to 24 h) and skipped automatically. New keys cannot use `gemini-2.5-flash` / `-flash-lite`
  ("no longer available to new users"); the defaults avoid them.

Stop / reset:

```bash
docker compose down            # stop, keep data
docker compose down -v         # stop and DELETE all data (database, vectors, files, model cache)
```

## URLs and ports

| What | URL / port |
|---|---|
| **Web UI** | <http://localhost:5173> |
| API | <http://localhost:8000> (interactive docs: `/docs`) |
| Health | <http://localhost:8000/health/live>, `/health/ready` |
| Prometheus metrics | <http://localhost:8000/metrics> |
| MinIO console | <http://localhost:9001> (login: `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` from `.env`) |
| PostgreSQL | `localhost:5432` |
| Redis cache / broker | `localhost:6379` / `localhost:6380` |
| ChromaDB | `localhost:8001` |

## Using the app

1. **Documents** - a compact upload strip (drag and drop or *Upload PDFs*), a KPI row (documents, pages indexed,
   tables, figures) and the document list. The list is a table by default, with an optional grid. Search, sort
   (recent, name, pages, tables, notes) and status filters (ready, processing, needs attention). Each row shows live
   per-page indexing progress; *notes* opens a details panel with the processing notes in plain words, and the `...`
   menu has Ask, Open PDF, Retry failed pages, Copy document ID and Delete. Identical files (any filename) are
   detected and not re-processed.
2. **Ask** - three resizable panels (drag the dividers; double-click resets); the sources panel and the main
   navigation both collapse:
   * *Sources*: pick one or more ready documents (none selected = all), reopen recent conversations.
   * *Conversation*: a live step indicator (scope, understand, search, rank, draft, verify) shows the actual search
     queries. Answers appear only after verification, as a *Verified answer* card: each statement carries numbered
     citations, and a source list names the exact table cell or passage. Calculations show a breakdown: the formula,
     each input with the citation it came from, and the recomputed result. Per answer: copy with sources and
     regenerate (skips the answer cache). *Export* downloads the whole conversation as Markdown with every citation.
     Unsupported questions get a refusal card; provider outages get a Retry button. The question box stays at the bottom.
   * *Evidence*: the newest answer opens its first source automatically; an evidence strip lists every cited page of
     the answer (step through them with the arrows). The cited region is highlighted and the rest of the page dimmed.
     Page navigation, zoom presets, fit width / fit page, arrow-key paging. On small screens the panels become tabs.
     A conversation can be linked directly: `/workspace?session=<session id>`.
3. **Insights** - four sections, all computed from recorded events:
   * *Question outcomes*: answered (verified), refused and no reply (error or stopped), which always add up to the
     questions asked; outcome breakdown, questions per day (chart or table) and answered questions by type.
   * *Model usage*: calls and tokens per model, calls per purpose, calls per question.
   * *Performance*: median and 95th-percentile latency per purpose, ingestion time and cost per document.
   * *Reliability*: failed model calls split into recovered (a fallback model or retry succeeded) and unresolved,
     by cause; the processing pipeline (extract, figures, embed) as a flow per document scope (current or deleted
     documents); a failure log of pipeline tasks and model calls with filters, full error text and Retry for open
     tasks on current documents.

Theme: Light / Dark / System switch at the bottom of the sidebar (remembered per browser).

Sample documents: put PDFs in `datasets/samples/` (`mkdir -p datasets/samples`; PDFs are git-ignored). The evaluation uses annual reports
(Form 10-K) named `AAPL_2024_10K.pdf`, `MSFT_2024_10K.pdf`, `TSLA_2024_10K.pdf`, `NVDA_2024_10K.pdf`,
`WMT_2024_10K.pdf`, `JNJ_2024_10K.pdf`, `XOM_2024_10K.pdf`, `JPM_2024_10K.pdf` (download from the companies' investor
pages or SEC EDGAR) plus a scanned sample `SCANNED_DOCVQA_sample.pdf`.

Example questions (with the Apple 10-K selected):

* "What were Apple's total net sales in fiscal year 2024?"
* "By what percentage did Apple's Services net sales grow from fiscal 2023 to fiscal 2024?"
* With Apple and Microsoft selected: "How much higher were Apple's total net sales than Microsoft's total revenue?"
* Trap (must be refused): "What will Apple's total net sales be in fiscal year 2027?"

API example:

```bash
curl -F "file=@datasets/samples/AAPL_2024_10K.pdf" http://localhost:8000/api/v1/documents/upload
curl http://localhost:8000/api/v1/documents                       # status, pages indexed, warnings
curl -N -X POST http://localhost:8000/api/v1/chat/stream -H "Content-Type: application/json" \
     -d '{"question":"What were total net sales in fiscal 2024?","document_ids":["<document id>"]}'
# add "fresh": true to regenerate an answer without the answer cache
```

## Local Python environment (venv)

Docker is all you need to run the system. A local virtual environment is only for running the tests, evaluation or
helper scripts on your machine.

```bash
# from the DocuMind AI folder
python -m venv .venv

# activate
.venv\Scripts\activate            # Windows (cmd / PowerShell)
source .venv/bin/activate         # macOS / Linux / Git Bash:  source .venv/Scripts/activate

python -m pip install --upgrade pip
pip install -r requirements.txt   # installs backend/requirements.txt
```

Tesseract (only needed to run OCR code outside Docker):

* Windows: install from <https://github.com/UB-Mannheim/tesseract/wiki>; the code auto-detects
  `C:\Program Files\Tesseract-OCR\tesseract.exe`
* macOS: `brew install tesseract` | Debian/Ubuntu: `sudo apt-get install tesseract-ocr`

The backend needs the Docker services (Postgres, Redis, MinIO, Chroma) when it runs outside Docker; point `.env`
at `localhost` and use the published ports above (`CHROMA_PORT=8001`).

**VS Code**: the repository ships `.vscode/settings.json`, which selects `.venv` as the interpreter, adds `backend/`
to the analysis path (so `from app...` and `pytest` resolve, with no yellow "import could not be resolved"
warnings) and silences the CSS linter's false warnings on Tailwind's `@tailwind` / `@apply`. After creating the venv,
run *Python: Select Interpreter* once if VS Code does not pick it up, then *Developer: Reload Window*.

## Tests

Run inside the worker container (no local setup, same dependencies as production):

```bash
docker compose exec worker python -m pytest tests/unit -q                 # fast, no services needed
docker compose exec worker python -m pytest tests/integration -q          # failure-recovery tests on the real stack
```

On Windows Git Bash prefix with `MSYS_NO_PATHCONV=1` and set `PYTHONIOENCODING=utf-8`.

| Suite | Covers |
|---|---|
| `tests/unit` (49) | number parsing, safe calculator, claim verifier (incl. table-label citations), chunker, table detection, bbox orientation for pages rotated 0/90/180/270, OCR, LLM router (cooldowns, withdrawn models, request-too-large, daily quota, all-models-busy) |
| `tests/integration` (8) | resume only the failed page/stage after a transient fault, idempotent re-runs, duplicate upload, corrupt PDF rejection, lease exclusivity and expiry, permanent failure reported not silent, retry redoes only what failed, embedding-quota deferral then backfill |

The integration tests use the offline hash embedder and PDFs without images, and `tests/conftest.py` turns the
vision OCR off, so tests never spend API quota.

## Evaluation

34 cases in [evaluation/cases.json](evaluation/cases.json) (13 lookups, 6 calculations, 5 cross-document comparisons,
4 narrative, 6 unanswerable / out-of-scope / false-premise traps) plus the 18 DocVQA questions in
`datasets/ground_truth/` for the scanned document: 52 in total.

```bash
python evaluation/validate_gold.py                 # confirms every expected number is on the cited PDF page
python evaluation/run_eval.py --pause 8            # runs everything whose documents are ingested
python evaluation/run_eval.py --category lookup calculation
python evaluation/run_eval.py --ids q01 c01 t01 --min-pass-rate 0.9
python evaluation/run_eval.py --provider-retries 3 --provider-wait 45   # defaults shown
```

`run_eval.py` needs only the Python standard library (plus `pymupdf` for the region check) and a running API
(`API_URL`, default `http://localhost:8000`). It scores numeric correctness, citation validity (every claim cited,
expected page cited, bbox well-formed), **region accuracy** (the cited box, cut out of the real PDF, contains the
evidence number), refusal on traps, and latency. Cases whose documents are not ingested are reported as *skipped*,
never silently dropped. Reports are written to `evaluation/reports/eval_<timestamp>.{json,md}`.

* **Provider outages are not wrong answers.** When every model is busy or out of quota, the runner waits and asks the
  case again (`--provider-retries`, `--provider-wait`); what is still left over is reported as `provider_errors`,
  next to `pass_rate_excluding_provider_errors`.
* **Scanned cases** are scored the DocVQA way: punctuation-insensitive, a near match on the best span of the answer
  (edit similarity >= 0.8, so an OCR slip such as "A. G. Monk" for "A. C. Monk" passes; numbers must match exactly),
  or the gold answer's content words for long free-text answers. Financial cases stay exact.

Free-tier LLM limits apply: use `--pause` and expect the full run to take 20-40 minutes.

## Development mode

To run your working-tree code without rebuilding images, create `docker-compose.override.yml` (git-ignored):

```yaml
services:
  api:
    command: ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload", "--reload-dir", "/app/app"]
    volumes: ["./backend:/app", "./migrations:/migrations:ro"]
  worker:
    volumes: ["./backend:/app", "./migrations:/migrations:ro"]
  scheduler:
    volumes: ["./backend:/app", "./migrations:/migrations:ro"]
```

The API reloads on change; restart the worker after editing pipeline code: `docker compose restart worker scheduler`.
UI development: `cd frontend && npm install && npm run dev` (Vite on port 5173; set `VITE_API_URL` if the API is elsewhere).

## Logs and monitoring

Every service writes structured logs with UTC and local millisecond timestamps, service name, logger, message and
the bound context (`job_id`, `page`, `stage`, `request_id`, ...):

* `docker compose logs -f worker` (JSON, stdout)
* `logs/<service>.log` readable, `logs/<service>.jsonl` machine readable (rotating, git-ignored)

```
2026-12-22 19:11:33.404 +0530 | INFO    | worker | app.ingestion.pipeline | stage succeeded | job_id=... page=12 stage=embed attempt=1 duration_ms=1511
```

Lifecycle events: HTTP requests (with duration), upload registration, job start/finalize, every stage start/success/
failure with duration and backoff, verification results with rejection reasons, and a summary per answered question
(latency, tokens, per-step timings). Metrics: `/metrics` (Prometheus format). Usage and cost per document and per
purpose: Insights page or `GET /api/v1/admin/usage`.

## Configuration reference

All settings are environment variables (`.env`); see `.env.example` and `backend/app/core/config.py`.

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY`, `GEMINI_MODEL` | - / `gemini-3-flash-preview` | primary LLM (LLM work only, never embeddings) |
| `GEMINI_MODEL_FALLBACKS` | `gemini-3.1-flash-lite,gemini-flash-lite-latest,gemini-3.5-flash-lite,gemini-3.6-flash` | tried in order; each has its own free quota |
| `GROQ_API_KEY`, `GROQ_MODEL` | - / `openai/gpt-oss-20b` | text fallback after Gemini |
| `GROQ_MODEL_FALLBACKS` | `openai/gpt-oss-120b,qwen/qwen3.8-27b` | each has its own TPM / daily budget |
| `LLM_TIMEOUT_S` | 60 | per-request timeout for ingestion calls (Gemini and Groq) |
| `LLM_QUERY_TIMEOUT_S` | 25 | per-request timeout while a user waits for an answer (analyze, rerank, generate, verify); a hung model fails over to the next one |
| `LLM_RETRY_ROUNDS`, `LLM_RETRY_MAX_WAIT_S` | 2 / 15 | extra passes over the chain when every model is only briefly busy |
| `VISION_OCR_ASSIST` | true | add a Gemini vision transcript to every scanned page (best effort; Tesseract text always kept) |
| `GEMINI_RPM_LIMIT`, `GEMINI_TPM_LIMIT` | 15 / 1,000,000 | shared limiter, set to your quota |
| `EMBEDDING_PROVIDER` | `minilm` | `minilm` (local), `gemini`, or `hash` (offline tests only) |
| `WORKER_CONCURRENCY` | 3 | pages processed in parallel per worker; use 1 on a low-RAM machine |
| `DESCRIBE_FIGURES` | true | describe charts/figures with the vision LLM (uses LLM quota) |
| `MAX_FIGURE_DESCRIPTIONS_PER_PAGE` | 3 | largest figures first; the rest are flagged |
| `EMBED_DEFER_AFTER_S` | 900 | if a provider asks to wait longer, index by keywords now and backfill vectors later |
| `MAX_ATTEMPTS` | 6 | stage retries before a stage is marked failed |
| `API_AUTH_ENABLED`, `API_SECRET_KEY` | off | require `X-API-Key` on every request |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | allowed browser origins |

## Operations

```bash
# Retry only the failed/waiting stages of a document's job (finished pages are untouched)
curl -X POST http://localhost:8000/api/v1/jobs/<job_id>/retry

# Re-embed every document after changing EMBEDDING_* (extraction is reused)
curl -X POST http://localhost:8000/api/v1/admin/reindex

# Delete a document (revokes it immediately, purges vectors and files)
curl -X DELETE http://localhost:8000/api/v1/documents/<document_id>

# Database shell
docker compose exec postgres psql -U <POSTGRES_USER> -d <POSTGRES_DB>
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `429 RESOURCE_EXHAUSTED` / `llm model cooling down` in logs | Free-tier quota of one model. The router skips it and uses the next model in the chain; embeddings are local so ingestion is not affected. Add models to the fallback lists, or wait for the daily reset |
| `404 ... no longer available to new users` | That model is withdrawn for your key; it is skipped for 24 h. Remove it from `GEMINI_MODEL` / `GEMINI_MODEL_FALLBACKS` |
| "AI provider unavailable while answering" | Every model in the chain is cooling down at once; the message says when the soonest one is back. Retry then |
| Answers are refused although the answer is in the PDF | Check the document is `ready`/`ready_with_warnings`, check `logs/api.log` for `verification result` lines (they list why each claim was rejected) |
| Page shows "keyword search only" warning | The embedding step was deferred; it is backfilled automatically, or call `/admin/reindex` |
| UI is blank / cannot reach API | `curl localhost:8000/health/ready`; check `CORS_ORIGINS` and `frontend/public/config.js` (`API_URL`) |
| Port already in use | Change the left side of the `ports:` mapping in `docker-compose.yml` |
| Yellow "Import ... could not be resolved" in VS Code | Create `.venv` and install `requirements.txt` (see [venv](#local-python-environment-venv)), then select it as the interpreter |
| PDF viewer says "offline" / "fake worker failed" | The UI or API server was not reachable at that moment (Docker stopped, or containers restarting after a rebuild). Make sure Docker Desktop is running, wait a few seconds, press **Retry** in the viewer. Rebuild the UI with `--no-deps` so the API is not restarted with it |
| UI looks old after an update | Rebuild the UI container (`docker compose --profile ui up -d --build --no-deps frontend`) and hard-refresh the browser (Ctrl+Shift+R) |
| Machine freezes / out of memory | `WORKER_CONCURRENCY=1`, close other apps; no model larger than MiniLM runs locally |
| Git Bash rewrites `/tmp/...` paths passed to `docker exec` | prefix with `MSYS_NO_PATHCONV=1` |
| MinIO image build fails | needs internet access to download Go modules during the first build |

## Project layout

```
backend/app/         FastAPI app: api, core, database, ingestion, extraction, transformation,
                     workers, retrieval, intelligence, providers, cache, storage, monitoring, prompts
backend/tests/       unit, integration (recovery)
frontend/src/        React + Vite + Tailwind + PDF.js, in one file: App.jsx (every page and component), main.jsx (entry), index.css (theme tokens)
evaluation/          cases.json, run_eval.py, validate_gold.py, reports/
datasets/            samples/ (PDFs, git-ignored), ground_truth/
infrastructure/      minio/Dockerfile (MinIO built from source)
migrations/          SQL migrations (applied automatically)
scripts/             make_env.py
logs/                runtime logs (git-ignored)
requirements.txt     local venv dependencies (includes backend/requirements.txt)
```
