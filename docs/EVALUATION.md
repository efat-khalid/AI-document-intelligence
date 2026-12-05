# Evaluation report

All numbers below were **measured** by running the scripts in `backend/eval/` on the dataset they generate.
Hardware: a 2-vCPU Linux cloud sandbox (Python 3.13, PostgreSQL 16 + pgvector, Redis 7, Tesseract 5.3.4).
Reproduce with:

```bash
cd backend
python eval/generate_dataset.py --out eval/dataset --seed 7
CELERY_EAGER=true LLM_PROVIDER=heuristic python eval/evaluate.py --reset             # rule-based
CELERY_EAGER=true LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=... python eval/evaluate.py --reset   # LLM
python eval/benchmark.py --api http://localhost:8000      # against the running docker stack
```

Raw outputs: `backend/eval/results/report_<provider>.json`, `errors_<provider>.json`, `benchmark.json`.

## 1. Labelled dataset

`generate_dataset.py` renders every document from a JSON record, so the ground truth is exact.

| Group | Files | Invoices | Notes |
|---|---|---|---|
| Digital PDFs | 48 | 48 | 4 layouts (T1–T4), 1–30 line items, multi-page invoices with "Page x of y" |
| Scanned documents | 32 | 32 | PDF / PNG / JPG / TIFF; light, medium and heavy degradation (rotation ±2.5°, blur, noise, JPEG q=35–85, 150–200 DPI) |
| Multi-invoice batch PDF | 1 | 20 | 23 pages, invoice boundaries must be detected |
| XLSX ledger (2 sheets) | 1 | 12 | line-item rows, mirrors 12 PDFs; 2 deliberate disagreements for cross-verification |
| CSV ledger | 1 | 4 | different column names ("Vendor", "Grand Total", "VAT") |
| Legacy XLS | 1 | 6 | title row above the header |
| Duplicate submission | 1 | 1 | same invoice uploaded under another name |
| Corrupted files | 3 | – | truncated PDF, garbage PNG, fake XLSX |
| **Total** | **88** | **123** | 30 expected validation findings injected (wrong totals, wrong line amounts, duplicates, cross-mismatches) |

Layout **T4** uses wording the rule-based extractor was not written for ("Reference", "Issued on", "Purchaser",
"Net", "Levy", "Payable"). It measures how well the extractor generalises to unseen layouts.
Limitation: the data is synthetic and was created by the same author as the extractor, so T1–T3 results for
the rule-based extractor are optimistic. Real-world invoices would be harder.

## 2. Results: rule-based extractor (`LLM_PROVIDER=heuristic`, no API key)

### Documents

| Metric | Value |
|---|---|
| Valid documents processed successfully | **85 / 85 (100%)** |
| Failure rate on valid documents | **0%** |
| Corrupted inputs correctly detected (rejected at upload or marked failed with a reason) | **3 / 3** |
| Invoices detected (recall) | **123 / 123 (100%)**, 0 spurious |
| Batch PDF segmentation | 20 / 20 invoices with correct page ranges |

### Field-level extraction accuracy (123 invoices × 8 fields)

| Field | Accuracy |
|---|---|
| invoice_number | 82.1% |
| invoice_date | 98.4% |
| supplier_name | 99.2% |
| customer_name (incl. correctly returning null when absent) | 84.6% |
| subtotal | 82.9% |
| tax | 83.7% |
| total | 83.7% |
| currency | 100% |
| **Overall** | **89.3%** |
| Invoices with all 8 fields correct | 80.5% |
| Line items, precision / recall | 99.5% / 98.5% (648 items) |
| **Hallucination rate** (value returned for a field absent from the document) | **0%** |

By layout: **T1 98.2% · T2 99.4% · T3 98.8% · T4 (unseen) 38.1%**.
By source: digital PDF 85.2% (≈99% excluding T4), scans 79.7–84.4%, spreadsheets (XLSX/XLS/CSV) and batch PDF 100%.

**Interpretation:** rules are near-perfect on layouts they were written for and fail on new wording.
That gap is why the LLM extractor exists. Because of the evidence check, the rule-based path still returns
null rather than wrong values when it does not recognise a label (0% hallucination). The missing values then
raise `MISSING_FIELD` errors, so the invoices go to review instead of being silently accepted.

### Validation

| Metric | Value |
|---|---|
| Injected issues detected (TOTAL_MISMATCH, LINE_ITEM_MISMATCH, DUPLICATE_INVOICE, CROSS_MISMATCH, CROSS_VERIFIED) | **27 / 30 (90%)** |
| Missed | 3, all ledger cross-checks whose PDF counterpart is a T4 document. The rule-based extractor did not read that PDF's invoice number, so there was nothing to match. |

On scanned documents the arithmetic rules also catch **OCR misreads** that the ground truth does not label as
issues. Example: subtotal OCR'd as `392905.00` instead of `3929.05` → `LINE_ITEMS_SUM_MISMATCH` + `TOTAL_MISMATCH`.
These count as "errors on clean invoices" in the raw report (27% of clean invoices carry ≥1 error, mostly T4
missing fields and OCR digit errors), but in each case the flag points at a real extraction problem.

### Processing time (inline mode, 2 vCPU, one document at a time)

| Kind | Mean per document |
|---|---|
| Digital PDF (1–2 pages) | 34 ms |
| CSV / XLS / XLSX | 53 ms / 76 ms / 323 ms |
| Batch PDF (23 pages, 20 invoices) | 288 ms |
| Scanned PNG / JPG / TIFF (1 page, OCR) | 1.3–1.4 s |
| Scanned PDF (1 page rendered at 300 DPI + OCR) | 3.1 s |
| Overall p50 / p95 | 43 ms / 3.1 s |

## 3. Large-document benchmark (real Celery workers, `--concurrency=4`, 2 vCPU)

| File | Pages | End-to-end | Throughput | Invoices found |
|---|---|---|---|---|
| Digital PDF, 985 invoices | **1,006** | **13.3 s** | **75.7 pages/s** | 985 / 985 |
| Digital PDF, 400 invoices | 408 | 5.3 s | 77.0 pages/s | 400 / 400 |
| Scanned image-only PDF (300 DPI OCR) | 60 | 169.6 s | 0.35 pages/s | 60 / 60 |

OCR is CPU-bound and is the bottleneck: ≈2.8 s per page per core here. Page batches are independent Celery
tasks, so throughput grows roughly linearly with worker cores (`docker compose up --scale worker=N`).
Lowering `OCR_DPI` to 200 roughly halves OCR time at some accuracy cost.

## 4. Results: LLM extractor

> **Pending.** This section will be filled with measured numbers from
> `LLM_PROVIDER=anthropic python eval/evaluate.py --reset` once an API key is configured.
> No LLM numbers are claimed until that run exists.

## 5. Test suite

`pytest`: **69 tests, all passing** (`docs/test-results.txt`, JUnit XML in `docs/test-results.xml`), covering
file-type detection, normalisation, digital/scanned/multi-page/corrupted/password-protected PDFs, OCR (PNG and
multi-frame TIFF), spreadsheet parsing (multi-sheet XLSX, CSV with `;` and cp1252, XLS with a title row, corrupted
XLSX), segmentation, rule-based and LLM extraction (fake LLM with hallucinations, null handling, provider failure →
fallback), all validation rules, and every API endpoint (auth, multi-upload with rejections, status/progress
history, results, failed → reprocess, duplicates on both sides, PDF↔Excel cross-verification, manual correction →
re-validation and audit trail, keyword/semantic/hybrid search and filters, stats, delete).
