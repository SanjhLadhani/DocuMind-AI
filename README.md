# DocuMind AI

DocuMind AI lets you **upload PDFs and ask questions about them**. Every answer shows **where it came from**: the
document, the page, and the exact spot on the page, highlighted. If the documents do not contain the answer,
DocuMind **says so instead of guessing**.

It works with normal PDFs, tables, charts and scanned (photographed) pages.

* How it works inside: [ARCHITECTURE.md](ARCHITECTURE.md)
* Built for Assignment 03: Multi-Modal Document ETL & Citation-Verified Q&A System

## Contents

1. [What it can do](#what-it-can-do)
2. [What you need](#what-you-need)
3. [Start it in 5 steps](#start-it-in-5-steps)
4. [Where to open things](#where-to-open-things)
5. [How to use the app](#how-to-use-the-app)
6. [Run the tests](#run-the-tests)
7. [Measure the quality (evaluation)](#measure-the-quality-evaluation)
8. [Settings](#settings)
9. [Useful commands](#useful-commands)
10. [Logs](#logs)
11. [For developers](#for-developers)
12. [Problems and fixes](#problems-and-fixes)
13. [Folder structure](#folder-structure)

## What it can do

| Feature | In simple words |
|---|---|
| Reads PDFs in the background | Upload a file and keep working. Each page is processed on its own, so if something breaks, only that page is redone. |
| Handles scanned pages | Pages that are just images are read with OCR (text recognition) and an AI vision model. |
| Understands tables | Numbers in financial tables are stored cell by cell, so they can be quoted exactly. |
| Smart search | Combines keyword search with meaning-based search, then lets an AI pick the best matches. |
| Checked answers | Every sentence is checked against its source before you see it. Maths is done by a calculator, not by the AI. |
| Shows the proof | Click a citation number and the PDF opens on that page with the exact cell or line highlighted. |
| Stays up when AI services are busy | If one AI model is slow or out of free quota, it automatically switches to the next one. |
| Dashboard | Shows how many questions were answered, which AI models were used, speed, and any failures. |
| Light and dark theme | Switch at the bottom of the sidebar. |

## What you need

| You need | Why |
|---|---|
| **Docker Desktop** | Runs everything. Give it at least 6 GB of memory and about 8 GB of free disk. |
| **Git** | To download the code. |
| **A Gemini API key** (free) | Get one at <https://aistudio.google.com/apikey>. Used for the AI answers. |
| A Groq API key (free, optional) | Get one at <https://console.groq.com>. Used as a backup AI when Gemini is busy. |
| Python 3.11 (optional) | Only to run tests or the evaluation outside Docker. |
| Node 20+ (optional) | Only to work on the web page without Docker. |

The "meaning-based search" model (MiniLM, about 90 MB) runs **on your own computer**. It needs no GPU and no API key.
Gemini and Groq are only used for the AI answers.

## Start it in 5 steps

```bash
# 1. Download the code
git clone git@github.com:SanjhLadhani/MyLearnings.git
cd "MyLearnings/DocuMind AI"

# 2. Create the settings file (.env). It asks for your API keys; press Enter to skip one.
python scripts/make_env.py
#    Or copy .env.example to .env and fill it in by hand.
#    Never share or commit .env: it holds your keys (git already ignores it).

# 3. Start the backend (database, storage, search, API and background workers)
docker compose up -d --build

# 4. Start the web app
docker compose --profile ui up -d --build --no-deps frontend

# 5. Check that everything is healthy
curl http://localhost:8000/health/ready
```

If all is well you will see `"status":"ok"`. Now open **<http://localhost:5173>**.

Good to know the first time:

* The first build takes several minutes (the file storage service, MinIO, is built from source).
* The search model (about 90 MB) downloads once, the first time a document is processed.
* The database sets itself up automatically.
* AI requests go through a list of models: first Gemini, then backup Gemini models, then Groq models. Each free model
  has its own limit, so the list gives you more total capacity. A model that is busy or out of quota is skipped
  automatically and tried again later.

To stop:

```bash
docker compose down        # stop, keep your data
docker compose down -v     # stop and DELETE all data (documents, answers, everything)
```

## Where to open things

| What | Address |
|---|---|
| **The app** | <http://localhost:5173> |
| API | <http://localhost:8000> (try-it-yourself docs at `/docs`) |
| Health check | <http://localhost:8000/health/ready> |
| Metrics | <http://localhost:8000/metrics> |
| File storage console (MinIO) | <http://localhost:9001> (user and password are in `.env`) |
| Database (PostgreSQL) | `localhost:5432` |
| Cache / job queue (Redis) | `localhost:6379` / `localhost:6380` |
| Search index (ChromaDB) | `localhost:8001` |

## How to use the app

The app has three pages, in the sidebar on the left.

### 1. Documents

* **Upload**: drag PDFs onto the upload bar, or click *Upload PDFs*.
* **Progress**: each document shows how many pages are done. It updates live.
* **Find documents**: search by name, filter by status (ready, processing, needs attention), and sort them.
* **Table or grid**: the list is a table by default; you can switch to cards.
* **Details**: click *notes* on a row to see processing notes in plain words (for example, "2 pages read with OCR").
* **More actions** (the `...` button): ask about this document, open the PDF, retry failed pages, copy its ID, delete.
* Uploading the same file twice (even with a different name) does not process it again.

### 2. Ask

The screen has three panels. Drag the lines between them to resize; double-click a line to reset it.

* **Sources (left)**: tick the documents you want to search. If none are ticked, all documents are searched. Your
  recent conversations are listed below.
* **Conversation (middle)**: type a question at the bottom and press Enter. While it works you see each step:
  scope, understand, search, rank, draft, verify (with a timer).
  * Answers appear only after they are checked, marked **Verified answer**.
  * Each sentence has small numbers. These are the citations.
  * For calculations you see the formula, each number used and where it came from, and the result.
  * Buttons on each answer: **copy** (with sources) and **regenerate** (ask again for a fresh answer).
  * **Export** saves the whole conversation as a Markdown file.
  * If the documents cannot answer the question, you get a clear "No verified answer" message.
* **Evidence (right)**: the PDF. Click a citation number and it jumps to the right page with the exact spot
  highlighted. Use the arrows to step through all evidence of an answer. You can zoom, fit the page, and move between
  pages.

On a small screen the three panels become tabs. You can share a conversation link: `/workspace?session=<id>`.

### 3. Insights

A dashboard built only from real recorded data, in four parts:

* **Question outcomes**: how many questions were answered, refused, or got no reply (error or stopped). These
  always add up to the total.
* **Model usage**: which AI models were used, how often, and how many tokens.
* **Performance**: how long each step takes, and how long each document took to process.
* **Reliability**: failures split into *recovered* (a backup model or retry fixed it) and *unresolved*; the
  processing steps as a flow; and a failure log you can filter, with a Retry button where it helps.

### Sample documents and questions

Put PDFs in `datasets/samples/` (create it with `mkdir -p datasets/samples`; PDFs are not stored in git). The tests
and evaluation use company annual reports (10-K) named `AAPL_2024_10K.pdf`, `MSFT_2024_10K.pdf`, `TSLA_2024_10K.pdf`,
`NVDA_2024_10K.pdf`, `WMT_2024_10K.pdf`, `JNJ_2024_10K.pdf`, `XOM_2024_10K.pdf`, `JPM_2024_10K.pdf` (download them from
the company websites or SEC EDGAR) and a scanned sample, `SCANNED_DOCVQA_sample.pdf`.

Try these:

* "What were Apple's total net sales in fiscal year 2024?"
* "By what percentage did Apple's Services net sales grow from fiscal 2023 to fiscal 2024?"
* With Apple and Microsoft ticked: "How much higher were Apple's total net sales than Microsoft's total revenue?"
* A trick question (it should refuse): "What will Apple's total net sales be in fiscal year 2027?"

Using the API directly:

```bash
curl -F "file=@datasets/samples/AAPL_2024_10K.pdf" http://localhost:8000/api/v1/documents/upload
curl http://localhost:8000/api/v1/documents          # list documents and their status
curl -N -X POST http://localhost:8000/api/v1/chat/stream -H "Content-Type: application/json" \
     -d '{"question":"What were total net sales in fiscal 2024?","document_ids":["<document id>"]}'
# add "fresh": true to get a new answer instead of a saved one
```

## Run the tests

The tests run inside Docker, so you do not need to install anything:

```bash
docker compose exec worker python -m pytest tests/unit -q          # quick tests (49)
docker compose exec worker python -m pytest tests/integration -q   # recovery tests on the real system (8)
```

On Windows Git Bash, put `MSYS_NO_PATHCONV=1` in front and set `PYTHONIOENCODING=utf-8`.

* **Quick tests** check number reading, the calculator, the answer checker, table detection, rotated pages, OCR,
  and the switching between AI models.
* **Recovery tests** break things on purpose (a crashed worker, a broken PDF, a duplicate upload, an AI quota
  running out) and check that the system recovers, redoes only what failed, and never hides a failure.

The tests never use your AI quota.

## Measure the quality (evaluation)

There are 52 test questions with known correct answers: 34 about the company reports in
[evaluation/cases.json](evaluation/cases.json) (lookups, calculations, comparisons, summaries, and trick questions
that must be refused) and 18 about the scanned document.

```bash
python evaluation/validate_gold.py              # checks every expected answer really is on the stated page
python evaluation/run_eval.py --pause 8         # runs all questions whose documents are uploaded
python evaluation/run_eval.py --category lookup calculation
python evaluation/run_eval.py --ids q01 c01 t01 --min-pass-rate 0.9
```

It checks: is the number right, does every sentence have a citation, is the right page cited, does the highlighted
box really contain the number, and are trick questions refused. Results are saved in `evaluation/reports/`.

* If the AI services are busy, the question is asked again later. Questions that still fail because of the service
  are counted separately, not as wrong answers.
* Scanned-page answers allow small OCR typos (like "A. G. Monk" for "A. C. Monk"), but numbers must match exactly.
* Free AI limits make a full run take about 20-40 minutes.

## Settings

All settings live in `.env` (see `.env.example`). The ones you may want to change:

| Setting | Default | What it does |
|---|---|---|
| `GEMINI_API_KEY` | - | your Gemini key |
| `GEMINI_MODEL` | `gemini-3-flash-preview` | main AI model |
| `GEMINI_MODEL_FALLBACKS` | `gemini-3.1-flash-lite,gemini-flash-lite-latest,gemini-3.5-flash-lite,gemini-3.6-flash` | backup Gemini models, tried in order |
| `GROQ_API_KEY`, `GROQ_MODEL` | - / `openai/gpt-oss-20b` | backup AI after Gemini |
| `GROQ_MODEL_FALLBACKS` | `openai/gpt-oss-120b,qwen/qwen3.8-27b` | more backup models |
| `LLM_TIMEOUT_S` | 60 | how long to wait for the AI while processing documents (seconds) |
| `LLM_QUERY_TIMEOUT_S` | 25 | how long to wait for the AI while you wait for an answer; after that it tries the next model |
| `VISION_OCR_ASSIST` | true | also read scanned pages with the AI vision model |
| `DESCRIBE_FIGURES` | true | let the AI describe charts and images |
| `WORKER_CONCURRENCY` | 3 | pages processed at the same time; use 1 on a slow or low-memory computer |
| `EMBEDDING_PROVIDER` | `minilm` | search model: `minilm` (on your computer), `gemini`, or `hash` (tests only) |
| `MAX_ATTEMPTS` | 6 | how many times a failed step is retried |
| `API_AUTH_ENABLED`, `API_SECRET_KEY` | off | require a key (`X-API-Key`) for every request |
| `CORS_ORIGINS` | `http://localhost:5173,...` | which websites may call the API |

The full list is in `backend/app/core/config.py`.

## Useful commands

```bash
# Retry only the failed pages of a document
curl -X POST http://localhost:8000/api/v1/jobs/<job_id>/retry

# Rebuild the search index after changing the search model
curl -X POST http://localhost:8000/api/v1/admin/reindex

# Delete a document and everything made from it
curl -X DELETE http://localhost:8000/api/v1/documents/<document_id>

# Open the database
docker compose exec postgres psql -U <POSTGRES_USER> -d <POSTGRES_DB>
```

## Logs

Every service writes a log with timestamps:

* live: `docker compose logs -f worker`
* files: `logs/<service>.log` (easy to read) and `logs/<service>.jsonl` (for tools)

Example line:

```
2026-12-22 19:11:33.404 +0530 | INFO | worker | app.ingestion.pipeline | stage succeeded | job_id=... page=12 stage=embed duration_ms=1511
```

The logs record uploads, every processing step (with how long it took), every retry, why an answer sentence was
rejected, and a summary of every question. Usage numbers are on the Insights page and at `GET /api/v1/admin/usage`.

## For developers

**Python environment (optional).** Only needed to run tests or scripts outside Docker:

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows
source .venv/bin/activate         # macOS / Linux  (Git Bash: source .venv/Scripts/activate)
pip install -r requirements.txt
```

For OCR outside Docker, install Tesseract: Windows from <https://github.com/UB-Mannheim/tesseract/wiki>, macOS
`brew install tesseract`, Ubuntu `sudo apt-get install tesseract-ocr`.

**VS Code.** The included `.vscode/settings.json` picks the `.venv` and removes false "import could not be resolved"
warnings. If needed, run *Python: Select Interpreter*, then *Developer: Reload Window*.

**Live code reload.** Create `docker-compose.override.yml` (git ignores it) so Docker uses your local code:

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

The API reloads by itself. After changing processing code, run `docker compose restart worker scheduler`.

**Web app.** The whole web app is in one file, `frontend/src/App.jsx`. To work on it without Docker:
`cd frontend && npm install && npm run dev`. After changes, rebuild the container:
`docker compose --profile ui up -d --build --no-deps frontend`.

## Problems and fixes

| Problem | Fix |
|---|---|
| `429 RESOURCE_EXHAUSTED` or "model cooling down" in the logs | One model ran out of free quota. It is skipped and the next model is used. Wait for the daily reset or add more backup models. |
| `404 ... no longer available to new users` | That model is not available for your key. Remove it from the model settings. |
| "AI provider unavailable while answering" | Every model is busy at once. The message says when to try again. |
| An answer is refused but the PDF has it | Check the document is *Ready*. `logs/api.log` explains why each sentence was rejected. |
| An answer takes long | A model is slow. After 25 seconds DocuMind switches to the next model by itself. |
| "Keyword search only" warning on a page | The meaning-based index will be added later automatically, or run the reindex command. |
| The app is blank or cannot reach the API | Run `curl localhost:8000/health/ready`. Check `CORS_ORIGINS` and `frontend/public/config.js`. |
| PDF viewer says "offline" | Docker was stopped or restarting. Start Docker Desktop, wait a few seconds, click **Retry**. |
| The app looks old after an update | Rebuild it (`docker compose --profile ui up -d --build --no-deps frontend`) and press Ctrl+Shift+R. |
| "Port already in use" | Change the port on the left side of `ports:` in `docker-compose.yml`. |
| Yellow import warnings in VS Code | Create the `.venv` (see [For developers](#for-developers)) and select it. |
| Computer freezes or runs out of memory | Set `WORKER_CONCURRENCY=1` and close other apps. |
| Git Bash changes `/tmp/...` paths | Put `MSYS_NO_PATHCONV=1` in front of the command. |
| MinIO build fails | The first build needs internet access. |

## Folder structure

```
backend/app/       the server: API, document processing, search, answer checking, AI model switching
backend/tests/     unit tests and recovery tests
frontend/src/      the web app (App.jsx = every page, main.jsx = start point, index.css = colours)
evaluation/        test questions, the evaluation script, and its reports
datasets/          sample PDFs (not in git) and correct answers for the scanned sample
infrastructure/    how the file storage (MinIO) is built
migrations/        database setup (runs automatically)
scripts/           make_env.py, creates your .env
logs/              log files (not in git)
requirements.txt   Python packages for the optional local environment
```
