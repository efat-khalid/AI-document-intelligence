# Architecture

## Component diagram

```mermaid
flowchart LR
    U[User / browser] -->|upload, review, search| FE[Next.js frontend :3000]
    FE -->|REST + X-API-Key| API[FastAPI :8000]
    API -->|store original file| FS[(File storage volume)]
    API -->|metadata, results| PG[(PostgreSQL 16 + pgvector)]
    API -->|enqueue job| R[(Redis broker)]
    R --> W1[Celery worker]
    R --> W2[Celery worker ...N]
    W1 & W2 -->|read file| FS
    W1 & W2 -->|pages, invoices, issues, chunks + embeddings| PG
    W1 & W2 -->|structured extraction| LLM{{LLM provider<br/>Claude / OpenAI / Gemini / Ollama<br/>or rule-based}}
    W1 & W2 -->|OCR| T[Tesseract + OpenCV]
```

The API never does heavy work: an upload is validated, stored and queued in milliseconds, and the
response (`202 Accepted`) returns document IDs whose status the client polls.

## Processing pipeline

```mermaid
flowchart TD
    A[Upload] --> B{Detect type from magic bytes}
    B -->|reject| X[400 + reason: wrong type, macro workbook, empty, too large]
    B -->|pdf| P1[Count pages, split into batches of 25]
    P1 --> P2[Parallel batch tasks, Celery chord]
    P2 --> P3{Page has text layer?}
    P3 -->|yes| P4[PyMuPDF text]
    P3 -->|no| P5[Render 300 DPI → denoise, deskew, binarise → Tesseract]
    B -->|image| I1[Every TIFF frame → OCR]
    B -->|xlsx/xls/csv| S1[All sheets → header row detection → fuzzy column mapping → group rows by invoice no.]
    P4 & P5 & I1 --> SEG[Segment pages into invoices<br/>invoice-number changes, 'Page x of y']
    SEG --> EX[LLM extraction, JSON with value + confidence + evidence<br/>concurrent calls, rule-based fallback]
    S1 -->|tabular| VAL
    S1 -->|free-form sheet| EX
    EX --> EV[Evidence check: quote must exist in text AND contain the value<br/>otherwise value → null + warning]
    EV --> VAL[Deterministic validation, Decimal arithmetic]
    VAL --> XC[Duplicates + cross-verification PDF↔PDF, PDF↔Excel]
    XC --> IDX[Chunk + embed → pgvector; Postgres full-text]
    IDX --> D{Any error / risky warning?}
    D -->|yes| NR[needs_review]
    D -->|no| OK[completed]
```

## Key design decisions

| Decision | Why |
|---|---|
| **Python end to end (FastAPI + Celery)** instead of NestJS + Python workers | OCR, PDF, pandas and LLM SDKs are all Python. One language means one codebase and no inter-service protocol. The brief allows alternatives. |
| **PostgreSQL + pgvector** instead of a separate vector DB | Metadata, full-text search (`tsvector`), trigram matching and vector search live in one transactional store. Filters and semantic search combine in a single SQL query. Fewer services to secure and run. |
| **Per-page text-layer detection** | Mixed PDFs (some pages digital, some scanned) are common. OCR only runs where needed, so digital PDFs process at ~75 pages/s. |
| **Page batches as a Celery chord** | A 1,000-page PDF becomes ~40 independent tasks spread across all workers; `finalize` runs once all batches are done. Workers scale horizontally (`docker compose up --scale worker=N`). |
| **LLM returns evidence for every value; code verifies it** | Hallucination control is enforced in code, not just requested in the prompt. A value whose quoted evidence is not in the document, or doesn't contain that value, is discarded (set to null) and flagged. |
| **Validation is deterministic, never the LLM** | Arithmetic must be exact and explainable. `Decimal` everywhere, with a ±0.02 tolerance plus 0.01 per line for rounding. |
| **Spreadsheets parsed deterministically** | Ledgers are already structured. Header detection plus a synonym/fuzzy column map is exact, fast and free. The LLM is only used for free-form sheets. |
| **Provider-agnostic LLM layer** | `LLM_PROVIDER` switches between Claude, OpenAI, Gemini, a local Ollama model (data never leaves the server) or a rule-based extractor (no key needed, also the automatic fallback). |
| **Local embeddings (fastembed, bge-small)** | Semantic search without sending financial text to a third party and without per-call cost. |
| **Duplicates vs. cross-verification** | The same invoice in two PDFs (or two ledgers) is a *duplicate*. The same invoice in a PDF and a spreadsheet is *expected* and is *cross-verified* field by field. |

## Reliability

* `task_acks_late` + `reject_on_worker_lost`: a crashed worker's job is re-delivered.
* One bad page never fails a document: it is stored with `method=failed` and the document goes to review.
* Every stage writes a `processing_events` row (stage, status, message, duration), which the UI shows as history.
* Failed jobs keep their error message. `POST /api/documents/{id}/reprocess` or `POST /api/jobs/reprocess-failed` re-runs them idempotently (old results are cleared first). Attempts are counted.
* LLM calls retry with backoff and fall back to rule-based extraction, which is recorded on the invoice.

## Security

* Shared-secret API key (`X-API-Key`, constant-time compare), configurable CORS origins.
* Upload hardening: extension allow-list **and** magic-byte check (a renamed `.exe` is rejected), macro-enabled workbooks rejected, size and file-count limits, file names sanitised, files stored under random UUID folders.
* Spreadsheets are read as data only (no formula evaluation or macros). PDFs are parsed with PyMuPDF, never executed.
* Parameterised SQL through SQLAlchemy. Search snippets are HTML-escaped in the UI, with only `<mark>` re-allowed.
* Security headers (`nosniff`, `X-Frame-Options: DENY`, `frame-ancestors` limited to the frontend for previews). The container runs as a non-root user. Secrets come only from `.env`.
* **Production follow-ups** (out of scope for 5 days): per-user auth (OIDC/JWT) with roles instead of a shared key, a backend-for-frontend so the key is not in the browser, TLS termination, rate limiting, malware scanning of uploads, and object storage (S3) with encryption at rest.
