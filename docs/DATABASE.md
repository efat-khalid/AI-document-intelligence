# Database schema (PostgreSQL 16 + pgvector)

```mermaid
erDiagram
    documents ||--o{ pages : "has"
    documents ||--o{ invoices : "contains"
    documents ||--o{ processing_events : "history"
    documents ||--o{ chunks : "indexed as"
    invoices ||--o{ line_items : "has"
    invoices ||--o{ validation_issues : "flagged by"
    invoices ||--o{ corrections : "audit trail"
    invoices |o--o{ chunks : "summarised in"

    documents {
        uuid id PK
        text filename
        text file_type "pdf|image|xlsx|xls|csv"
        text sha256 "exact-duplicate detection"
        text status "queued|processing|extracting|completed|needs_review|failed"
        float progress
        int page_count
        int pages_done
        text error
        int attempts
        uuid duplicate_of
        int processing_ms
        jsonb meta "sheet info, timings"
    }
    pages {
        int id PK
        uuid document_id FK
        int page_number "page or sheet index"
        text label "sheet name"
        text method "text|ocr|sheet|failed"
        text text "extracted text"
        float ocr_confidence
    }
    invoices {
        uuid id PK
        uuid document_id FK
        int page_start
        int page_end
        text source_ref "pages 3-4 / Sheet1 rows 2-5"
        text invoice_number
        date invoice_date
        text supplier_name
        text customer_name
        numeric subtotal
        numeric tax
        numeric total
        text currency
        jsonb field_meta "confidence, evidence, verified per field"
        text extraction_method "llm:anthropic:model | heuristic | sheet"
        text dedupe_key "norm(supplier)|norm(invoice_no)"
        text review_status "ok|needs_review|approved"
    }
    line_items {
        int id PK
        uuid invoice_id FK
        int position
        text description
        numeric quantity
        numeric unit_price
        numeric amount
    }
    validation_issues {
        int id PK
        uuid invoice_id FK
        text code "MISSING_FIELD, TOTAL_MISMATCH, DUPLICATE_INVOICE, CROSS_MISMATCH ..."
        text severity "error|warning|info"
        text field
        text message
        jsonb details "expected/actual, differences"
        uuid related_invoice_id
    }
    processing_events {
        int id PK
        uuid document_id FK
        text stage "upload|ingest|ocr|extract|validate|index|done|error"
        text status
        text message
        int duration_ms
    }
    corrections {
        int id PK
        uuid invoice_id FK
        text field
        text old_value
        text new_value
        text corrected_by
    }
    chunks {
        int id PK
        uuid document_id FK
        uuid invoice_id FK
        int page_number
        text text
        vector embedding "384-dim"
    }
```

## Indexes

| Index | Purpose |
|---|---|
| `GIN (to_tsvector('english', chunks.text))` | keyword / full-text search |
| `HNSW (chunks.embedding vector_cosine_ops)` | semantic nearest-neighbour search |
| `GIN (invoices.supplier_name gin_trgm_ops)` | fast fuzzy `ILIKE` supplier filter |
| `invoices(invoice_number)`, `invoices(dedupe_key)`, `invoices(invoice_date)`, `invoices(total)` | duplicate checks, cross-verification, filters |
| `documents(sha256)`, `documents(status)`, `documents(created_at)` | exact-duplicate upload detection, job dashboards |

Money is `NUMERIC(18,4)` (never float). Deleting a document cascades to all derived rows.
Tables and indexes are created idempotently at API start-up (`app/db.py:init_db`). In production these would be Alembic migrations.
