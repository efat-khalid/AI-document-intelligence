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

Measured in the Linux sandbox described above (embeddings: hash fallback). See section 4 for the LLM comparison.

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

## 4. Results: LLM extractor (`openai/gpt-oss-120b` via Groq free tier)

Same 88 files / 123 invoices, same scoring. Run on the Docker stack on a Windows 11 PC (Docker Desktop / WSL 2)
with `LLM_PROVIDER=openai`, `OPENAI_BASE_URL=https://api.groq.com/openai/v1`, `LLM_RPM=20`, `LLM_CONCURRENCY=2`.
Raw output: `backend/eval/results/report_openai.json`.

**Clean run check:** 100 invoices were extracted by the LLM, 22 deterministically from spreadsheets, and **1** fell back
to the rule-based extractor after repeated `429 Too Many Requests` responses (inside the 20-invoice batch PDF).
The numbers below include that one invoice.

### Rule-based vs. LLM

| Metric | Rule-based | **LLM (gpt-oss-120b)** |
|---|---|---|
| Valid documents processed / corrupted detected | 85/85 · 3/3 | **85/85 · 3/3** |
| Invoice detection recall (spurious) | 100% (0) | **100% (0)** |
| **Overall field accuracy** | 89.3% | **98.7%** |
| invoice_number | 82.1% | **97.6%** |
| invoice_date | **98.4%** | 95.9% |
| supplier_name | 99.2% | 99.2% |
| customer_name (incl. correct nulls) | 84.6% | **99.2%** |
| subtotal / tax / total | 82.9% / 83.7% / 83.7% | **98.4% / 100% / 100%** |
| currency | 100% | 99.2% |
| Invoices with all 8 fields correct | 80.5% | **90.2%** |
| Line items precision / recall | 99.5% / 98.5% | 99.4% / 98.3% |
| **Hallucination rate** | 0% | **0%** |
| Accuracy on known layouts T1 / T2 / T3 | 98.2 / 99.4 / 98.8% | 95.8 / 98.8 / 98.8% |
| **Accuracy on unseen layout T4** | 38.1% | **98.75%** |
| Scans: JPG / PDF / PNG / TIFF | 79.7 / 82.8 / 79.7 / 84.4% | **98.4 / 98.4 / 90.6 / 96.9%** |
| Injected validation issues detected | 90% (27/30) | **100% (30/30)** |
| Clean invoices carrying ≥1 error flag | 27.3% | **12.7%** |
| Mean time per single-invoice document | 0.03–3 s | ~11–12 s |
| Batch PDF (20 invoices) | 0.3 s | 279 s |

### Interpretation

* **Generalisation is the LLM's main gain.** On the layout the rules were not written for, accuracy rose from
  38% to 99%. On the layouts the rules were tuned for, both approaches are within a few points of each other.
* **Scanned documents improve a lot** (≈80% → 90–98%). The model reads past OCR noise that breaks regular
  expressions, while the evidence check still discards values it cannot ground in the OCR text.
* **No hallucinations in either mode.** For the 10 invoices with no customer printed, the LLM correctly
  returned null (customer_name 99.2%), and the evidence check rejected anything not found in the text.
* **Validation benefits downstream.** Because invoice numbers are now read on every layout, all PDF↔Excel
  cross-checks found their counterpart (100% vs 90% detection), and false error flags halved (27% → 13%).
* **Where the LLM is weaker:** `invoice_date` (95.9% vs 98.4%) and the T1 layout. The most likely cause is
  that T1 prints dates as `dd/mm/yyyy`: 7 of the 21 T1 invoices have a day ≤ 12, which makes them ambiguous, and an
  `mm/dd` reading would pass the evidence check because both numbers appear in the quote. Confirm with the
  per-field errors in `errors_openai.json`. Mitigations: a per-supplier
  or per-locale date-format hint in the prompt, or flagging ambiguous numeric dates for review.
* **Cost of the accuracy is latency.** About 11 s per document here, dominated by the client-side
  `LLM_RPM=20` throttle that keeps within the free tier and by the provider's response time. With a paid tier,
  `LLM_RPM=0` and a higher `LLM_CONCURRENCY` remove the throttle. The rule-based extractor remains the automatic
  fallback when the provider is unavailable, so processing never fails because of the LLM.

### Recommended production setting

Use the LLM as the primary extractor for PDFs and images, keep deterministic parsing for structured spreadsheets,
and keep the rule-based extractor as a fallback. This combination gives 98.7% field accuracy, 0% hallucination and
100% detection of the injected validation issues on this dataset.

## 5. Test suite

`pytest`: **71 tests, all passing** (`docs/test-results.txt`, JUnit XML in `docs/test-results.xml`), covering
file-type detection, normalisation, digital/scanned/multi-page/corrupted/password-protected PDFs, OCR (PNG and
multi-frame TIFF), spreadsheet parsing (multi-sheet XLSX, CSV with `;` and cp1252, XLS with a title row, corrupted
XLSX), segmentation, rule-based and LLM extraction (fake LLM with hallucinations, null handling, provider failure →
fallback), all validation rules, and every API endpoint (auth, multi-upload with rejections, status/progress
history, results, failed → reprocess, duplicates on both sides, PDF↔Excel cross-verification, manual correction →
re-validation and audit trail, keyword/semantic/hybrid search and filters, stats, delete).
