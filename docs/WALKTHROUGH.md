# Walkthrough recording script (about 8–10 minutes)

Before recording: run `docker compose up --build`, generate the sample dataset on the host
(`cd backend && pip install -r requirements-dev.txt && python eval/generate_dataset.py --out eval/dataset`),
and open http://localhost:3000.

1. **Intro (30 s).** The problem, and the architecture diagram from README.md.
2. **Upload (1 min).** Drag in a mix: 3 digital PDFs, 2 scans (PNG + TIFF), `batch_multi_invoice.pdf`,
   `ledger_lines.xlsx`, `ledger_summary.csv`, `corrupted_truncated.pdf`, plus a renamed `.exe` if you like (it gets rejected).
   Point out the live progress bars and statuses.
3. **Failure handling (30 s).** The corrupted PDF shows `failed` with a reason. Click *Reprocess*.
4. **Review a document (2 min).** Open a digital PDF: preview on the left; fields, confidence and evidence quotes on
   the right. Open `digital_005_T2.pdf`: **TOTAL_MISMATCH** error, and the cross-verification against the Excel ledger.
5. **Correct a value (1 min).** Fix the total and click *Save corrections*: validation re-runs, the error disappears,
   and the correction history appears. Then *Approve*.
6. **Scanned document (1 min).** Open a heavy scan and show the *Extracted text* tab (OCR with confidence).
   Show how an OCR misread is caught by the arithmetic checks.
7. **Batch PDF (30 s).** One file, 20 invoices: tabs per invoice, and the iframe jumps to each invoice's page.
8. **Cross-verification and duplicates (1 min).** `ledger_lines.xlsx`: **CROSS_MISMATCH** with differing totals.
   Upload `duplicate_of_digital_000.pdf`: **DUPLICATE_INVOICE** on both copies.
9. **Search (1 min).** Hybrid search "toner cartridge"; semantic search "travel booking"; filters (supplier, amount range, needs review).
10. **API (30 s).** http://localhost:8000/docs: try `GET /api/jobs/stats`.
11. **Tests & metrics (1 min).** Show `docs/test-results.txt` (69 passing) and `docs/EVALUATION.md` (1,006-page PDF in
    13.3 s, accuracy table, hallucination 0%).
12. **Wrap-up (30 s).** Design choices (evidence-verified LLM output, deterministic validation, pgvector) and next steps.
