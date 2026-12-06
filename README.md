# AI-Powered Document Intelligence System

Upload invoices, receipts, scanned PDFs, images and spreadsheets. The system extracts structured invoice data with
OCR and an LLM, validates the arithmetic, detects duplicates, cross-verifies PDFs against other PDFs and Excel/CSV
ledgers, and makes everything searchable (keyword + semantic) through a REST API and a web UI.

**Stack:** FastAPI · Celery + Redis · PostgreSQL 16 + pgvector · PyMuPDF · Tesseract + OpenCV · pandas/openpyxl/xlrd ·
Claude / OpenAI / Gemini / Ollama (pluggable) · fastembed · Next.js 16 · Docker Compose

| | |
|---|---|
| Architecture & design decisions | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Database schema | [docs/DATABASE.md](docs/DATABASE.md) |
| Evaluation report (measured metrics) | [docs/EVALUATION.md](docs/EVALUATION.md) |
| Test results | [docs/test-results.txt](docs/test-results.txt) |
| AI prompts & AI-assistance disclosure | [docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md) |

```mermaid
flowchart LR
    FE[Next.js UI] -->|REST| API[FastAPI]
    API --> PG[(Postgres + pgvector)]
    API -->|jobs| R[(Redis)] --> W[Celery workers<br/>PDF text · OCR · sheets · LLM · validation]
    W --> PG
    W --> LLM{{LLM provider}}
```

## Features

| Requirement | Implementation |
|---|---|
| **1. Document processing** | PDF (per-page text-layer detection, OCR fallback for scanned pages), JPG/PNG/TIFF (multi-frame), XLSX/XLS/CSV (all sheets, header-row detection, fuzzy column mapping, encoding and delimiter sniffing). Poor scans are denoised, deskewed and binarised. Corrupted, password-protected or mismatched files are rejected or failed with a clear reason. Large PDFs are split into page batches processed in parallel. |
| **2. AI extraction** | Invoice no., date, supplier, customer, subtotal, tax, total, currency, line items → JSON with per-field confidence and **evidence**. Evidence is verified against the document text, and unverifiable values become `null` instead of invented. Multi-invoice PDFs are segmented automatically. |
| **3. Validation** | Missing fields, invalid/negative/zero amounts, tax > subtotal, unusual tax rate, qty × price ≠ amount, Σ line items ≠ subtotal, subtotal + tax ≠ total, future/old dates, invalid currency, low confidence, duplicates (file hash, supplier + number, near-duplicates), **PDF↔PDF and PDF↔Excel cross-verification**. Problem invoices are flagged `needs_review`. |
| **4. REST API** | Upload (multi-file), status/progress/history, results, raw page text, original file, search, manual corrections (re-validates and keeps an audit trail), approve, reprocess one or all failed jobs, cross-verify two documents, stats. OpenAPI docs at `/docs`. |
| **5. Database & search** | Normalised schema with processing history and correction audit. Postgres full-text + trigram keyword search, pgvector semantic search, hybrid ranking (reciprocal rank fusion), filters (supplier, customer, dates, amount range, currency, review status, file type). |
| **6. Frontend** | Drag-and-drop multi-upload, live progress, side-by-side document preview and editable extracted fields with confidence and evidence, validation panel, line-item editor, review queue, search page. |
| **7. Tests & evaluation** | 71 automated tests; synthetic labelled dataset (88 files / 123 invoices); evaluation and large-document benchmark scripts with measured results. |

## Quick start (Docker, recommended)

Requirements: Docker Desktop (Windows/macOS) or Docker Engine + Compose (Linux), and about 6 GB of RAM for Docker.

```bash
git clone https://github.com/efat-khalid/AI-document-intelligence.git
cd AI-document-intelligence
cp .env.example .env          # Windows PowerShell: copy .env.example .env
# edit .env: set API_KEY, and LLM_PROVIDER + its key (or keep LLM_PROVIDER=heuristic for no-LLM mode)
docker compose up --build
```

| Service | URL |
|---|---|
| Web UI | http://localhost:3000 |
| API + interactive docs | http://localhost:8000/docs |
| Health | http://localhost:8000/health |

The first build downloads the OCR engine and the local embedding model, which takes a few minutes. To scale OCR throughput:
`docker compose up --scale worker=3`.

### Choosing the LLM

| `LLM_PROVIDER` | Needs | Notes |
|---|---|---|
| `anthropic` | `ANTHROPIC_API_KEY` | default model `claude-haiku-5-5` (override with `LLM_MODEL`) |
| `openai` | `OPENAI_API_KEY` | default `gpt-4o-mini` |
| `gemini` | `GEMINI_API_KEY` (free tier at aistudio.google.com) | default `gemini-2.5-flash` (override with `LLM_MODEL`) |
| `openai` + `OPENAI_BASE_URL=https://api.groq.com/openai/v1` | Groq key (free tier) | any OpenAI-compatible API (Groq, OpenRouter...); set `LLM_MODEL`, e.g. `llama-3.3-70b-versatile` |
| `ollama` | Ollama running locally (`ollama pull qwen2.5:7b`) | free; data never leaves your machine |
| `heuristic` | nothing | rule-based extractor; also used automatically if the LLM fails |

## Local development without Docker

```bash
# Postgres 16 with pgvector, Redis and Tesseract must be installed and running
cd backend
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql+psycopg2://docintel:docintel@localhost:5432/docintel
uvicorn app.main:app --reload                       # API
celery -A app.worker.celery_app worker -Q default,ocr  # worker (or set CELERY_EAGER=true to run jobs inline)

cd ../frontend && npm install && npm run dev        # UI on :3000
```

## Tests and evaluation

```bash
cd backend
# tests need a Postgres database named docintel_test (user/password docintel)
pytest -q

python eval/generate_dataset.py --out eval/dataset          # 88 files, 123 labelled invoices
CELERY_EAGER=true python eval/evaluate.py --reset            # writes eval/results/report_<provider>.json
python eval/benchmark.py --api http://localhost:8000         # 1,000-page and scanned PDFs vs running stack
```

Run the evaluation **inside Docker** (uses the LLM configured in `.env`, separate database so your data is untouched). `--subset 2` keeps the run to ~37 LLM calls for free-tier quotas; drop it for the full dataset. Set `LLM_RPM` in `.env` below your provider's per-minute limit. The report counts any invoices that fell back to rules (`llm_fallback_invoices`), and those runs are not clean:

```bash
docker compose exec db createdb -U docintel docintel_eval
docker compose exec -e DATABASE_URL=postgresql+psycopg2://docintel:docintel@db:5432/docintel_eval -e STORAGE_DIR=/tmp/eval -e CELERY_EAGER=true api sh -c "python eval/generate_dataset.py --out eval/dataset && python eval/evaluate.py --reset --subset 2"
docker compose cp api:/app/eval/results ./backend/eval/
```

Headline results ([EVALUATION.md](docs/EVALUATION.md), 88 files / 123 labelled invoices):

| | Rule-based (no key) | LLM (gpt-oss-120b via Groq) |
|---|---|---|
| Valid documents processed / corrupted detected | 100% · 3/3 | 100% · 3/3 |
| Overall field accuracy | 89.3% | **98.7%** |
| Unseen layout | 38.1% | **98.75%** |
| Scanned documents | 80–84% | **91–98%** |
| Hallucination rate | 0% | **0%** |
| Injected validation issues detected | 90% | **100%** |

A **1,006-page PDF is processed in 13.3 s** (text layer, 4 workers).

## API overview

All endpoints need the header `X-API-Key: <API_KEY>`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/documents` | Upload one or more files (multipart `files`) → `202` with document IDs |
| GET | `/api/documents` | List with status, progress, invoice counts (`?status=&file_type=&q=`) |
| GET | `/api/documents/{id}` | Status, progress, page counts, processing history |
| GET | `/api/documents/{id}/results` | Invoices, line items, field confidence/evidence, validation issues, corrections |
| GET | `/api/documents/{id}/pages` | Extracted text per page/sheet (method, OCR confidence) |
| GET | `/api/documents/{id}/file` | Original file |
| POST | `/api/documents/{id}/reprocess` | Re-run a document |
| POST | `/api/jobs/reprocess-failed` | Re-queue every failed document |
| GET | `/api/jobs/stats` | Counts, success/failure rate, average processing time |
| GET | `/api/invoices` | Filter invoices (supplier, customer, number, dates, totals, currency, review status) |
| GET / PATCH | `/api/invoices/{id}` | Read / correct fields and line items (re-validates, logs the correction) |
| POST | `/api/invoices/{id}/approve` | Mark as reviewed |
| GET | `/api/search` | `q`, `mode=keyword\|semantic\|hybrid` + filters |
| POST | `/api/cross-verify` | Compare all invoices of two documents (matched, mismatched, missing on either side) |

## Project structure

```
backend/
  app/
    api/            REST endpoints, auth, serializers
    pipeline/       detect (magic bytes), pdf, ocr, spreadsheet, segment
    extraction/     llm (providers), prompts, extractor (+ evidence verification), heuristic, normalize
    validation/     rules (arithmetic, missing fields...), crosscheck (duplicates, cross-verification)
    search/         embeddings, keyword / semantic / hybrid search
    services/       processing orchestration
    worker.py       Celery tasks (page-batch chord)
    models.py       database schema
  tests/            pytest suite
  eval/             dataset generator, evaluation, benchmark, results
frontend/           Next.js app (documents, document review, review queue, search)
docs/               architecture, database, evaluation, AI disclosure, test results
docker-compose.yml
```

## Known limitations & next steps

* Shared API key instead of per-user auth (OIDC/JWT + roles), and the key is visible to the browser. A
  backend-for-frontend would fix that.
* Segmentation of multi-invoice PDFs is rule-based (invoice-number changes, "Page x of y"). An LLM page classifier
  would handle invoices without visible numbers.
* Tesseract struggles with very poor scans and handwriting. A vision-LLM or a cloud OCR fallback for low-confidence
  pages is the natural next step.
* The evaluation data is synthetic. A sample of real company documents should be labelled before production.
* Schema is created at start-up; production would use Alembic migrations.
