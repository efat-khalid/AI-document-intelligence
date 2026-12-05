"""Document processing orchestration (called from Celery tasks).

PDF:    prepare → N parallel ingest_pdf_range tasks (text layer / OCR per page) → finalize
Image:  prepare → ingest_inline (OCR every frame) → finalize
Sheet:  prepare → ingest_inline (parse sheets + deterministic invoices) → finalize
finalize: segment pages into invoices → extract (LLM/heuristic) → validate → cross-check → index
"""
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db import SessionLocal
from app.extraction.extractor import extract_invoice
from app.extraction.schema import ExtractedInvoice, HEADER_FIELDS
from app.models import Chunk, Document, Invoice, LineItem, Page, ProcessingEvent, ValidationIssue
from app.pipeline import pdf as pdf_mod
from app.pipeline.ocr import ocr_image_bytes
from app.pipeline.pdf import CorruptedFileError
from app.pipeline.segment import segment_pages
from app.pipeline.spreadsheet import parse_spreadsheet
from app.search.embeddings import chunk_text, embed_texts
from app.validation.crosscheck import dedupe_key, find_cross_issues
from app.validation.rules import needs_review, validate_invoice

log = logging.getLogger(__name__)


def _now_ms() -> int:
    return int(time.time() * 1000)


def log_event(db: Session, doc_id, stage: str, status: str, message: str = "", duration_ms: int | None = None):
    db.add(ProcessingEvent(document_id=doc_id, stage=stage, status=status, message=message[:2000],
                           duration_ms=duration_ms))


def _set(db: Session, doc_id, **values):
    db.execute(update(Document).where(Document.id == doc_id).values(**values,
                                                                     updated_at=datetime.now(timezone.utc)))


# --------------------------------------------------------------------------- prepare
def prepare(doc_id: uuid.UUID) -> list[tuple[int, int]] | None:
    """Reset previous results, count pages. Returns PDF page batches, or None for inline ingestion."""
    s = get_settings()
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        if doc is None:
            raise ValueError(f"document {doc_id} not found")
        db.execute(delete(Invoice).where(Invoice.document_id == doc_id))
        db.execute(delete(Page).where(Page.document_id == doc_id))
        db.execute(delete(Chunk).where(Chunk.document_id == doc_id))
        doc.status, doc.progress, doc.pages_done, doc.error = "processing", 1.0, 0, None
        doc.attempts += 1
        doc.meta = {**(doc.meta or {}), "started_ms": _now_ms()}
        log_event(db, doc_id, "ingest", "started", f"attempt {doc.attempts}")
        db.commit()   # persist the attempt even if the file turns out to be unreadable
        batches = None
        if doc.file_type == "pdf":
            n = pdf_mod.page_count(doc.storage_path)     # raises CorruptedFileError
            doc.page_count = n
            step = max(1, s.pdf_batch_pages)
            batches = [(i, min(i + step - 1, n)) for i in range(1, n + 1, step)]
            log_event(db, doc_id, "ingest", "info", f"{n} pages in {len(batches)} batch(es)")
        db.commit()
        return batches


# --------------------------------------------------------------------------- ingest
def ingest_pdf_range(doc_id: uuid.UUID, start: int, end: int) -> dict:
    t0 = _now_ms()
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        results = pdf_mod.extract_pages(doc.storage_path, start, end)
        for r in results:
            db.add(Page(document_id=doc_id, page_number=r.page_number, method=r.method, text=r.text,
                        ocr_confidence=r.ocr_confidence, error=r.error))
        db.execute(update(Document).where(Document.id == doc_id).values(
            pages_done=Document.pages_done + len(results),
            progress=1 + 69.0 * (Document.pages_done + len(results)) / func_greatest(Document.page_count, 1)))
        ocr = sum(1 for r in results if r.method == "ocr")
        failed = sum(1 for r in results if r.method == "failed")
        log_event(db, doc_id, "ocr" if ocr else "ingest", "completed",
                  f"pages {start}-{end}: {len(results) - ocr - failed} text, {ocr} OCR, {failed} failed",
                  _now_ms() - t0)
        db.commit()
    return {"start": start, "end": end, "ocr": ocr, "failed": failed}


def func_greatest(a, b):
    from sqlalchemy import func
    return func.greatest(a, b)


def ingest_inline(doc_id: uuid.UUID) -> None:
    """Images and spreadsheets."""
    t0 = _now_ms()
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        if doc.file_type == "image":
            with open(doc.storage_path, "rb") as fh:
                data = fh.read()
            try:
                results = ocr_image_bytes(data)
            except Exception as exc:  # noqa: BLE001
                raise CorruptedFileError(f"Unreadable image: {exc}") from exc
            for i, r in enumerate(results, start=1):
                db.add(Page(document_id=doc_id, page_number=i, method="ocr", text=r.text,
                            ocr_confidence=round(r.confidence, 1)))
            doc.page_count = doc.pages_done = len(results)
            log_event(db, doc_id, "ocr", "completed", f"{len(results)} frame(s) OCR'd", _now_ms() - t0)
        else:
            sheets = parse_spreadsheet(doc.storage_path, doc.file_type)
            sheet_meta = []
            for sh in sheets:
                db.add(Page(document_id=doc_id, page_number=sh.index, label=sh.name, method="sheet", text=sh.text,
                            error=sh.error))
                sheet_meta.append({"index": sh.index, "name": sh.name, "rows": sh.rows,
                                   "column_map": sh.column_map, "invoices": len(sh.invoices), "error": sh.error})
                for inv in sh.invoices:
                    inv.page_start = inv.page_end = sh.index
                    _persist_invoice(db, doc, inv)
            doc.page_count = doc.pages_done = len(sheets)
            doc.meta = {**(doc.meta or {}), "sheets": sheet_meta}
            log_event(db, doc_id, "ingest", "completed",
                      f"{len(sheets)} sheet(s), {sum(m['invoices'] for m in sheet_meta)} tabular invoice(s)",
                      _now_ms() - t0)
        doc.progress = 70.0
        db.commit()


# --------------------------------------------------------------------------- persist & validate
def _persist_invoice(db: Session, doc: Document, ex: ExtractedInvoice) -> Invoice:
    meta = {f: {"confidence": m.confidence, "evidence": m.evidence, "verified": m.verified}
            for f, m in ex.meta.items()}
    meta["_notes"] = ex.notes
    inv = Invoice(document_id=doc.id, page_start=ex.page_start, page_end=ex.page_end, source_ref=ex.source_ref,
                  extraction_method=ex.method, field_meta=meta,
                  **{f: getattr(ex, f) for f in HEADER_FIELDS})
    inv.line_items = [LineItem(position=i, description=li.description, quantity=li.quantity,
                               unit_price=li.unit_price, amount=li.amount) for i, li in enumerate(ex.line_items)]
    inv.dedupe_key = dedupe_key(inv)
    inv.document = doc
    db.add(inv)
    db.flush()
    return inv


def revalidate(db: Session, inv: Invoice, with_peers: bool = True) -> list[ValidationIssue]:
    """Recompute every validation issue for an invoice (used after extraction and manual edits)."""
    db.execute(delete(ValidationIssue).where(ValidationIssue.invoice_id == inv.id))
    db.flush()
    inv.dedupe_key = dedupe_key(inv)
    meta = {k: v for k, v in (inv.field_meta or {}).items() if not k.startswith("_")}
    issues = validate_invoice(inv, meta, (inv.field_meta or {}).get("_notes", []))
    issues += find_cross_issues(db, inv)
    rows = [ValidationIssue(invoice_id=inv.id, code=i.code, severity=i.severity, field=i.field, message=i.message,
                            details=i.details, related_invoice_id=i.related_invoice_id) for i in issues]
    db.add_all(rows)
    if inv.review_status != "approved":
        inv.review_status = "needs_review" if needs_review(issues) else "ok"
    db.flush()
    if with_peers:
        for peer_id in {i.related_invoice_id for i in issues if i.related_invoice_id}:
            peer = db.get(Invoice, peer_id)
            if peer is not None:
                revalidate(db, peer, with_peers=False)
    return rows


def refresh_document_status(db: Session, doc_id) -> None:
    doc = db.get(Document, doc_id)
    if doc is None or doc.status in ("queued", "processing", "extracting", "failed"):
        return
    statuses = list(db.scalars(select(Invoice.review_status).where(Invoice.document_id == doc_id)))
    doc.status = "needs_review" if (not statuses or "needs_review" in statuses) else "completed"


# --------------------------------------------------------------------------- finalize
def finalize(doc_id: uuid.UUID) -> dict:
    t0 = _now_ms()
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        doc.status, doc.progress = "extracting", 72.0
        db.commit()
        pages = list(db.scalars(select(Page).where(Page.document_id == doc_id).order_by(Page.page_number)))
        failed_pages = [p.page_number for p in pages if p.method == "failed"]
        if pages and len(failed_pages) == len(pages):
            raise CorruptedFileError("No page could be read: " + (pages[0].error or "unknown error"))

        # ---- extraction
        if doc.file_type in ("pdf", "image"):
            segments = segment_pages([(p.page_number, p.text) for p in pages])
            log_event(db, doc_id, "extract", "started", f"{len(segments)} invoice segment(s) detected")
            db.commit()
            # LLM calls are I/O bound: run them concurrently, persist in document order
            def _extract(seg):
                return extract_invoice(seg.text, source=f"{doc.filename} {seg.pages}")

            workers = 1 if get_settings().llm_provider == "heuristic" else max(1, get_settings().llm_concurrency)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for k, (seg, ex) in enumerate(zip(segments, pool.map(_extract, segments)), start=1):
                    ex.page_start, ex.page_end, ex.source_ref = seg.page_start, seg.page_end, seg.pages
                    if ex.invoice_number is None and ex.total is None and ex.supplier_name is None:
                        ex.notes.append("no invoice data found in this segment")
                    _persist_invoice(db, doc, ex)
                    if k % 10 == 0 or k == len(segments):
                        doc.progress = 72 + 20.0 * k / max(len(segments), 1)
                        db.commit()
        else:
            # sheets without tabular invoice structure (e.g. an invoice laid out in Excel) → text extraction
            sheet_meta = (doc.meta or {}).get("sheets", [])
            for sm in sheet_meta:
                if sm["invoices"] == 0 and not sm.get("error"):
                    page = next(p for p in pages if p.page_number == sm["index"])
                    if page.text.strip():
                        ex = extract_invoice(page.text, source=f"{doc.filename} sheet {sm['name']}")
                        if ex.invoice_number or ex.total is not None:
                            ex.page_start = ex.page_end = sm["index"]
                            ex.source_ref = f"sheet {sm['name']}"
                            _persist_invoice(db, doc, ex)
            db.commit()

        invoices = list(db.scalars(select(Invoice).options(selectinload(Invoice.line_items))
                                   .where(Invoice.document_id == doc_id)))
        log_event(db, doc_id, "extract", "completed", f"{len(invoices)} invoice(s) extracted", _now_ms() - t0)

        # ---- validation + cross verification
        t1 = _now_ms()
        for inv in invoices:
            revalidate(db, inv)
        n_review = sum(1 for i in invoices if i.review_status == "needs_review")
        log_event(db, doc_id, "validate", "completed", f"{n_review} of {len(invoices)} need review", _now_ms() - t1)
        doc.progress = 95.0
        db.commit()

        # ---- search index
        t2 = _now_ms()
        _index(db, doc, pages, invoices)
        log_event(db, doc_id, "index", "completed", "search index updated", _now_ms() - t2)

        started = (doc.meta or {}).get("started_ms") or t0
        doc.processing_ms = _now_ms() - started
        doc.progress = 100.0
        doc.status = "needs_review" if (n_review or not invoices or failed_pages) else "completed"
        if failed_pages:
            doc.error = f"{len(failed_pages)} page(s) could not be read: {failed_pages[:20]}"
        log_event(db, doc_id, "done", "completed", f"status={doc.status}", doc.processing_ms)
        db.commit()
        return {"invoices": len(invoices), "needs_review": n_review}


def _index(db: Session, doc: Document, pages: list[Page], invoices: list[Invoice]) -> None:
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    texts, rows = [], []

    def inv_for_page(n):
        for inv in invoices:
            if inv.page_start is not None and inv.page_start <= n <= (inv.page_end or inv.page_start):
                return inv.id
        return None

    for p in pages:
        for c in chunk_text(p.text):
            rows.append(Chunk(document_id=doc.id, invoice_id=inv_for_page(p.page_number) if
                              doc.file_type in ("pdf", "image") else None, page_number=p.page_number, text=c))
            texts.append(c)
    for inv in invoices:  # one compact summary chunk per invoice improves semantic recall
        summary = (f"Invoice {inv.invoice_number or '?'} from {inv.supplier_name or '?'} to "
                   f"{inv.customer_name or '?'} dated {inv.invoice_date or '?'} total {inv.total or '?'} "
                   f"{inv.currency or ''}. Items: " +
                   "; ".join(li.description for li in inv.line_items if li.description)[:800])
        rows.append(Chunk(document_id=doc.id, invoice_id=inv.id, page_number=inv.page_start, text=summary))
        texts.append(summary)
    for i in range(0, len(rows), 64):
        vecs = embed_texts(texts[i:i + 64])
        for row, vec in zip(rows[i:i + 64], vecs):
            row.embedding = vec
    db.add_all(rows)
    db.flush()


# --------------------------------------------------------------------------- failure
def mark_failed(doc_id: uuid.UUID, error: str) -> None:
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        if doc is None:
            return
        doc.status, doc.error = "failed", error[:2000]
        started = (doc.meta or {}).get("started_ms")
        if started:
            doc.processing_ms = _now_ms() - started
        log_event(db, doc_id, "error", "failed", error)
        db.commit()
