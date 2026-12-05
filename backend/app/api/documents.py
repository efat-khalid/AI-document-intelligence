import hashlib
import os
import re
import shutil
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.api.serializers import document_out, invoice_out
from app.config import get_settings
from app.db import get_db
from app.models import Document, Invoice
from app.pipeline.detect import UnsupportedFileError, detect_file_type
from app.services.processing import log_event
from app.worker import enqueue

router = APIRouter(prefix="/api/documents", tags=["documents"], dependencies=[Depends(require_api_key)])


def _safe_name(name: str) -> str:
    name = os.path.basename(name or "upload").replace("\x00", "")
    name = re.sub(r"[^\w.\- ]", "_", name).strip() or "upload"
    return name[:200]


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    chunks, size = [], 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise UnsupportedFileError(f"File exceeds the {limit // (1024 * 1024)} MB limit")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("", status_code=202, summary="Upload one or more documents for processing")
async def upload_documents(files: list[UploadFile] = File(...), db: Session = Depends(get_db)):
    s = get_settings()
    if len(files) > s.max_files_per_request:
        raise HTTPException(400, f"At most {s.max_files_per_request} files per request")
    accepted, rejected = [], []
    for up in files:
        name = _safe_name(up.filename)
        try:
            data = await _read_limited(up, s.max_upload_mb * 1024 * 1024)
            file_type, mime = detect_file_type(name, data)
        except UnsupportedFileError as exc:
            rejected.append({"filename": name, "error": str(exc)})
            continue
        sha = hashlib.sha256(data).hexdigest()
        doc_id = uuid.uuid4()
        folder = os.path.join(s.storage_dir, str(doc_id))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "wb") as fh:
            fh.write(data)
        existing = db.scalar(select(Document).where(Document.sha256 == sha).order_by(Document.created_at).limit(1))
        doc = Document(id=doc_id, filename=name, file_type=file_type, mime_type=mime, size_bytes=len(data),
                       sha256=sha, storage_path=path, status="queued",
                       duplicate_of=existing.id if existing else None)
        db.add(doc)
        log_event(db, doc_id, "upload", "completed",
                  f"{len(data)} bytes" + (f"; identical file already uploaded as {existing.filename}" if existing else ""))
        db.commit()
        accepted.append(doc)
    for doc in accepted:
        enqueue(doc.id)
    return {"accepted": [document_out(d) for d in accepted], "rejected": rejected}


@router.get("", summary="List documents with status")
def list_documents(status: str | None = None, file_type: str | None = None, q: str | None = None,
                   limit: int = Query(50, le=500), offset: int = 0, db: Session = Depends(get_db)):
    stmt = select(Document)
    if status:
        stmt = stmt.where(Document.status == status)
    if file_type:
        stmt = stmt.where(Document.file_type == file_type)
    if q:
        stmt = stmt.where(Document.filename.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    docs = db.scalars(stmt.order_by(Document.created_at.desc()).limit(limit).offset(offset)).all()
    counts = dict(db.execute(select(Invoice.document_id, func.count()).where(
        Invoice.document_id.in_([d.id for d in docs])).group_by(Invoice.document_id)).all()) if docs else {}
    items = []
    for d in docs:
        o = document_out(d)
        o["invoice_count"] = counts.get(d.id, 0)
        items.append(o)
    return {"total": total, "items": items}


def _get_doc(db: Session, doc_id: uuid.UUID) -> Document:
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404, "Document not found")
    return doc


@router.get("/{doc_id}", summary="Processing status, progress and history of a document")
def get_document(doc_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = db.scalar(select(Document).options(selectinload(Document.events)).where(Document.id == doc_id))
    if doc is None:
        raise HTTPException(404, "Document not found")
    return document_out(doc, events=True)


@router.get("/{doc_id}/results", summary="Extracted invoices, line items and validation issues")
def get_results(doc_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = _get_doc(db, doc_id)
    invoices = db.scalars(select(Invoice).options(selectinload(Invoice.line_items), selectinload(Invoice.issues),
                                                  selectinload(Invoice.corrections))
                          .where(Invoice.document_id == doc_id)
                          .order_by(Invoice.page_start.nullslast(), Invoice.created_at)).all()
    return {"document": document_out(doc), "invoices": [invoice_out(i) for i in invoices]}


@router.get("/{doc_id}/pages", summary="Extracted raw text per page / sheet")
def get_pages(doc_id: uuid.UUID, start: int = 1, limit: int = Query(20, le=200), db: Session = Depends(get_db)):
    doc = db.scalar(select(Document).options(selectinload(Document.pages)).where(Document.id == doc_id))
    if doc is None:
        raise HTTPException(404, "Document not found")
    pages = [p for p in doc.pages if p.page_number >= start][:limit]
    return [{"page_number": p.page_number, "label": p.label, "method": p.method, "ocr_confidence": p.ocr_confidence,
             "error": p.error, "text": p.text} for p in pages]


@router.get("/{doc_id}/file", summary="Download the original file")
def get_file(doc_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = _get_doc(db, doc_id)
    if not os.path.exists(doc.storage_path):
        raise HTTPException(410, "Original file no longer stored")
    return FileResponse(doc.storage_path, media_type=doc.mime_type or "application/octet-stream",
                        filename=doc.filename, content_disposition_type="inline",
                        headers={"X-Content-Type-Options": "nosniff"})


@router.post("/{doc_id}/reprocess", status_code=202, summary="Re-run processing (e.g. a failed job)")
def reprocess(doc_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = _get_doc(db, doc_id)
    if doc.status in ("processing", "extracting"):
        raise HTTPException(409, "Document is currently being processed")
    doc.status, doc.progress, doc.error = "queued", 0.0, None
    log_event(db, doc.id, "upload", "info", "re-queued for processing")
    db.commit()
    enqueue(doc.id)
    return document_out(doc)


@router.delete("/{doc_id}", status_code=204, summary="Delete a document and its results")
def delete_document(doc_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = _get_doc(db, doc_id)
    folder = os.path.dirname(doc.storage_path)
    db.delete(doc)
    db.commit()
    shutil.rmtree(folder, ignore_errors=True)


jobs_router = APIRouter(prefix="/api/jobs", tags=["jobs"], dependencies=[Depends(require_api_key)])


@jobs_router.post("/reprocess-failed", status_code=202, summary="Re-queue every failed document")
def reprocess_failed(db: Session = Depends(get_db)):
    docs = db.scalars(select(Document).where(Document.status == "failed")).all()
    for d in docs:
        d.status, d.progress, d.error = "queued", 0.0, None
        log_event(db, d.id, "upload", "info", "bulk re-queue of failed job")
    db.commit()
    for d in docs:
        enqueue(d.id)
    return {"requeued": [str(d.id) for d in docs]}


@jobs_router.get("/stats", summary="Processing statistics")
def stats(db: Session = Depends(get_db)):
    by_status = dict(db.execute(select(Document.status, func.count()).group_by(Document.status)).all())
    total = sum(by_status.values())
    avg_ms = db.scalar(select(func.avg(Document.processing_ms)).where(Document.processing_ms.is_not(None)))
    inv_status = dict(db.execute(select(Invoice.review_status, func.count()).group_by(Invoice.review_status)).all())
    done = total - by_status.get("queued", 0) - by_status.get("processing", 0) - by_status.get("extracting", 0)
    return {
        "documents": total, "by_status": by_status, "invoices": sum(inv_status.values()),
        "invoices_by_review_status": inv_status,
        "avg_processing_ms": round(float(avg_ms), 1) if avg_ms else None,
        "success_rate": round((done - by_status.get("failed", 0)) / done, 4) if done else None,
        "failure_rate": round(by_status.get("failed", 0) / done, 4) if done else None,
    }
