# DocuMind AI - How It Works

This page explains how DocuMind AI is built and why, in plain words. For setup and usage, see the
[README](README.md).

## 1. The big picture

DocuMind does two jobs:

1. **Read documents.** When you upload a PDF, it is processed in the background, page by page. Text, tables, charts
   and scanned pages are turned into searchable pieces.
2. **Answer questions.** When you ask something, DocuMind finds the right pieces, writes an answer, **checks every
   sentence against its source**, and only then shows it to you, with citations that point to the exact spot on the
   page.

```
 Your browser (the web app, port 5173)
        |
 API server (port 8000) ------------ PostgreSQL    the main database: documents, pages, tables, cells,
        |                                          jobs, answers, citations, usage
        | hands work to                 ChromaDB   the "meaning" search index
        v                               MinIO      file storage for the original PDFs and images
 Job queue (Redis) --> Workers          Redis      a fast cache for answers and rate limits
        ^                |
 Scheduler (checks       +--> reads PDFs (PyMuPDF), reads scans (Tesseract OCR), search model (MiniLM, local)
 for stuck work)         +--> AI models: several Gemini models, then several Groq models as backups
```

### Why these tools

| Part | Tool | Why |
|---|---|---|
| Main database | PostgreSQL | keeps exact table numbers, supports keyword search, never loses data |
| Meaning search | ChromaDB | simple and keeps its data between restarts |
| File storage | MinIO | works like Amazon S3, so it can move to the cloud without code changes |
| Job queue | Celery + Redis | splits a document into page jobs and retries them when needed |
| Search model | MiniLM (runs locally) | free, no API limits, no graphics card needed |
| AI answers | Gemini first, then Groq | each free model has its own limit, so a list of models gives more capacity |
| Scanned pages | Tesseract + Gemini vision | Tesseract knows where each word is (for highlighting); the AI reads faint scans and tables better |

## 2. Reading a document

**When you upload:**

1. The file is checked (is it a real PDF, not too big, not password-protected).
2. A fingerprint (SHA-256) is taken. If the same file was uploaded before, it is not processed again.
3. The file is saved, and a job is created. The job and its "to do" message are saved together, so an upload can
   never be lost, even if the queue is down for a moment.

**Each page then goes through three steps:**

* **Extract**: pull out the text, find tables (rows, columns, headers, units like "in millions"), and find charts
  and images. Scanned pages are read with OCR, plus an AI vision reading of the whole page. Every piece remembers its
  exact position on the page, so it can be highlighted later.
* **Figure**: the AI writes a short description of each chart or image.
* **Embed**: the text is turned into numbers for meaning-based search, on your own computer.

Tables that continue on the next page are joined together at the end.

**Every step is saved when it finishes** (a "checkpoint"). If something crashes, the work restarts from the last
checkpoint, and only the unfinished page and step are redone.

### When things go wrong

| What happens | What DocuMind does |
|---|---|
| A worker crashes mid-page | The page's claim on that work runs out, and the scheduler hands it to another worker. Only that step is redone. |
| An AI service is busy | It waits a bit longer each time and tries again, up to 6 times. |
| An AI service says "come back tomorrow" | The page is made searchable by keywords now, and the meaning search is added later automatically. |
| A page keeps failing | That page is marked as failed and listed in the failure log. The rest of the document still works. |
| The queue is down during upload | The upload waits and is sent automatically when the queue is back. |
| The same file is uploaded again | It is reused, never processed twice. |
| A broken or locked PDF | It is rejected right away with a clear reason. |
| You click Retry | Only the failed pages are redone. Finished pages are left alone. |

**Nothing fails silently.** Every problem ends up as a visible note on the document (for example "2 pages read with
OCR" or "1 page failed").

## 3. Finding the right information

When you ask a question:

1. **Pick the documents**: the ones you ticked, or all of them.
2. **Understand the question**: the AI rewrites it clearly, splits it into smaller searches, and decides what kind of
   question it is (a lookup, a calculation, a comparison, or a summary).
3. **Search two ways and combine them**:
   * *keyword search* finds exact words and numbers;
   * *meaning search* finds text that means the same thing in other words.
   The two result lists are merged. Every selected document gets a fair share of results.
4. **Rank**: the AI scores which results really help, and nearby text (like a table's title) is added.
5. **Label the evidence**: each text block and each table cell gets a short label, so the answer can point to it.

Why both kinds of search? Meaning search alone misses exact numbers in tables. Keyword search alone misses questions
worded differently from the document. Together they cover both.

## 4. Checking every answer

The AI does not write the final answer freely. It returns a list of short statements, and each statement must say
which evidence labels it uses. For calculations it gives a **formula over table cells** (for example "cell A minus
cell B"), not a number it worked out itself.

Before you see anything, each statement is checked:

1. Every label it cites must really exist in the chosen documents.
2. Any number it quotes must match the table cell exactly.
3. Calculations are done by a safe calculator in code. It also checks units, so it never mixes, say, dollars with
   percentages. The number you see comes from the calculator, not the AI.
4. A second AI check confirms that each sentence is really supported by the text it cites.
5. Statements that fail get one chance to be fixed. If nothing can be verified, DocuMind **refuses** and says why.

Only verified statements are sent to your screen. Each citation knows the document, the page, the kind of evidence
(text, table cell, or figure) and its exact box on the page, so the app can highlight it. Statements based on blurry
scans carry a warning.

**Calculations are shown step by step.** The app shows the formula, each number that went into it, which citation
each number came from, and the result, so you can check every input yourself.

**Regenerate** asks the question again for a brand-new answer instead of reusing a saved one.

## 5. Staying fast and reliable

**Switching AI models automatically.** DocuMind has a list of AI models. It tries them in order and skips any model
that is "resting":

| Problem | How long the model rests |
|---|---|
| Overloaded or too slow | 15 seconds |
| Too many requests | as long as the service asks |
| Daily free limit used up | at least 1 hour |
| Model no longer available | 24 hours |

All parts of the system share this information, so no one keeps calling a resting model. While you wait for an
answer, a model gets 25 seconds before DocuMind moves on to the next one. If every model is resting, you are told
when to try again.

**Saving cost.** The search model runs on your computer, so reading documents costs AI calls only for describing
charts and scanned pages. A question costs about 4 AI calls (understand, rank, write, check). Answers to repeated
questions are saved and reused.

**Watching the system.**

* Every AI call is recorded: what it was for, which model, tokens, time, and whether it worked.
* The **Insights** page is built only from these real records. Question results always add up (answered + refused +
  no reply = all questions).
* A failed AI call counts as **recovered** if a backup model or a retry finished the same job within 10 minutes.
  Otherwise it counts as **unresolved**. Failures are grouped by cause (rate limit, overloaded, model withdrawn, bad
  output, network, timeout, request too large).
* Leftovers from deleted documents are shown separately, so they do not look like current problems.
* Health checks: `/health/live` and `/health/ready`. Metrics: `/metrics`.
* Logs: every service writes timestamped logs to `logs/`, including how long each step took.

## 6. Security

* Every database query is limited to the current user's organisation, so supporting many organisations is a settings
  change.
* An optional API key can be required for every request.
* Secret keys live only in `.env`, which is never committed to git.
* Uploaded files are checked and never run as programs.

## 7. Growing bigger

* More users or documents: run more API servers and more workers. They share nothing in memory.
* Moving to the cloud: MinIO becomes Amazon S3, PostgreSQL becomes a managed database, and ChromaDB becomes a hosted
  vector database. These are connection-setting changes, not code changes.
* Because work is split per page, a big document is processed by many workers at the same time.

## 8. Choices and their costs

* **A small local search model.** MiniLM is free and fast, but less precise than big cloud models on dense financial
  tables. Keyword search and AI ranking make up for it, and the model can be swapped with one command.
* **Answers appear only after checking.** This makes answers a little slower, but you never see an unchecked
  statement.
* **Extra AI calls for ranking and checking.** They cost more calls; saved answers and fair per-document limits keep
  this under control.
* **Table detection uses rules, not a trained model.** Very unusual table layouts can be split wrongly; such tables
  are marked with a note.

## 9. Known limits

* Free AI plans limit how many questions can be answered per minute and per day. When limits are hit, DocuMind uses
  backup models or keyword search instead of failing.
* The web app has no automatic browser test suite yet. Citation highlighting was checked by hand with a headless
  browser.
