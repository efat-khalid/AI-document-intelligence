import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.api.serializers import invoice_out
from app.db import get_db
from app.extraction.normalize import (clean_text, normalize_currency, normalize_invoice_number, parse_amount,
                                      parse_date)
from app.models import Correction, Document, Invoice, LineItem
from app.search.search import search
from app.services.processing import refresh_document_status, revalidate
from app.validation.crosscheck import compare_invoices

router = APIRouter(prefix="/api", tags=["invoices"], dependencies=[Depends(require_api_key)])

_FIELD_PARSERS = {"invoice_number": normalize_invoice_number, "invoice_date": parse_date,
                  "supplier_name": clean_text, "customer_name": clean_text, "subtotal": parse_amount,
                  "tax": parse_amount, "total": parse_amount, "currency": normalize_currency}


class LineItemIn(BaseModel):
    description: str | None = None
    quantity: str | float | None = None
    unit_price: str | float | None = None
    amount: str | float | None = None


class CorrectionIn(BaseModel):
    fields: dict[str, str | float | None] = Field(default_factory=dict,
                                                  description="Field name → corrected value (null clears it)")
    line_items: list[LineItemIn] | None = Field(None, description="If given, replaces all line items")
    corrected_by: str = "reviewer"
    approve: bool = False


class CrossVerifyIn(BaseModel):
    document_a: uuid.UUID
    document_b: uuid.UUID


def _load(db: Session, inv_id: uuid.UUID) -> Invoice:
    inv = db.scalar(select(Invoice).options(selectinload(Invoice.line_items), selectinload(Invoice.issues),
                                            selectinload(Invoice.corrections), selectinload(Invoice.document))
                    .where(Invoice.id == inv_id))
    if inv is None:
        raise HTTPException(404, "Invoice not found")
    return inv


@router.get("/invoices", summary="List / filter extracted invoices")
def list_invoices(supplier: str | None = None, customer: str | None = None, invoice_number: str | None = None,
                  date_from: date | None = None, date_to: date | None = None, min_total: Decimal | None = None,
                  max_total: Decimal | None = None, currency: str | None = None, review_status: str | None = None,
                  limit: int = Query(50, le=500), offset: int = 0, db: Session = Depends(get_db)):
    stmt = select(Invoice).options(selectinload(Invoice.issues))
    if supplier:
        stmt = stmt.where(Invoice.supplier_name.ilike(f"%{supplier}%"))
    if customer:
        stmt = stmt.where(Invoice.customer_name.ilike(f"%{customer}%"))
    if invoice_number:
        stmt = stmt.where(Invoice.invoice_number.ilike(f"%{invoice_number}%"))
    if date_from:
        stmt = stmt.where(Invoice.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(Invoice.invoice_date <= date_to)
    if min_total is not None:
        stmt = stmt.where(Invoice.total >= min_total)
    if max_total is not None:
        stmt = stmt.where(Invoice.total <= max_total)
    if currency:
        stmt = stmt.where(Invoice.currency == currency.upper())
    if review_status:
        stmt = stmt.where(Invoice.review_status == review_status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(Invoice.created_at.desc()).limit(limit).offset(offset)).all()
    return {"total": total, "items": [invoice_out(i, full=False) for i in rows]}


@router.get("/invoices/{inv_id}", summary="One invoice with line items, issues and correction history")
def get_invoice(inv_id: uuid.UUID, db: Session = Depends(get_db)):
    return invoice_out(_load(db, inv_id))


@router.patch("/invoices/{inv_id}", summary="Manually correct extracted values (re-validates automatically)")
def correct_invoice(inv_id: uuid.UUID, body: CorrectionIn, db: Session = Depends(get_db)):
    inv = _load(db, inv_id)
    meta = dict(inv.field_meta or {})
    notes = list(meta.get("_notes", []))
    for field, raw in body.fields.items():
        if field not in _FIELD_PARSERS:
            raise HTTPException(422, f"Unknown field '{field}'")
        new = None if raw in (None, "") else _FIELD_PARSERS[field](raw)
        if raw not in (None, "") and new is None:
            raise HTTPException(422, f"Could not parse value '{raw}' for {field}")
        old = getattr(inv, field)
        if old != new:
            db.add(Correction(invoice_id=inv.id, field=field, old_value=None if old is None else str(old),
                              new_value=None if new is None else str(new), corrected_by=body.corrected_by))
            setattr(inv, field, new)
        meta[field] = {"confidence": 1.0, "evidence": "manual correction", "verified": True, "manual": True}
        notes = [n for n in notes if not n.startswith(f"{field}:")]
    if body.line_items is not None:
        old_desc = f"{len(inv.line_items)} items"
        inv.line_items.clear()
        db.flush()
        for pos, li in enumerate(body.line_items):
            inv.line_items.append(LineItem(position=pos, description=clean_text(li.description),
                                           quantity=parse_amount(li.quantity), unit_price=parse_amount(li.unit_price),
                                           amount=parse_amount(li.amount)))
        db.add(Correction(invoice_id=inv.id, field="line_items", old_value=old_desc,
                          new_value=f"{len(body.line_items)} items", corrected_by=body.corrected_by))
        notes = [n for n in notes if not n.startswith("line item")]
    meta["_notes"] = notes
    inv.field_meta = meta
    if body.approve:
        inv.review_status = "approved"
    elif inv.review_status == "approved":
        inv.review_status = "ok"
    db.flush()
    revalidate(db, inv)
    refresh_document_status(db, inv.document_id)
    db.commit()
    db.expire_all()
    return invoice_out(_load(db, inv_id))


@router.post("/invoices/{inv_id}/approve", summary="Mark an invoice as reviewed/approved")
def approve_invoice(inv_id: uuid.UUID, db: Session = Depends(get_db)):
    inv = _load(db, inv_id)
    inv.review_status = "approved"
    db.add(Correction(invoice_id=inv.id, field="review_status", old_value="needs_review", new_value="approved"))
    refresh_document_status(db, inv.document_id)
    db.commit()
    db.expire_all()
    return invoice_out(_load(db, inv_id))


@router.get("/search", summary="Keyword, semantic or hybrid search with filters")
def search_documents(q: str | None = None, mode: str = Query("hybrid", pattern="^(keyword|semantic|hybrid)$"),
                     supplier: str | None = None, customer: str | None = None, date_from: date | None = None,
                     date_to: date | None = None, min_total: Decimal | None = None,
                     max_total: Decimal | None = None, currency: str | None = None,
                     review_status: str | None = None, file_type: str | None = None,
                     limit: int = Query(20, le=100), db: Session = Depends(get_db)):
    results = search(db, q, mode=mode, limit=limit, supplier=supplier, customer=customer, date_from=date_from,
                     date_to=date_to, min_total=min_total, max_total=max_total, currency=currency,
                     review_status=review_status, file_type=file_type)
    return {"query": q, "mode": mode, "count": len(results), "results": results}


@router.post("/cross-verify", summary="Compare the invoices of two documents (PDF↔PDF or PDF↔Excel/CSV)")
def cross_verify(body: CrossVerifyIn, db: Session = Depends(get_db)):
    docs = {d.id: d for d in db.scalars(select(Document).where(Document.id.in_([body.document_a, body.document_b])))}
    if len(docs) != 2:
        raise HTTPException(404, "Both documents must exist")

    def invs(doc_id):
        return db.scalars(select(Invoice).options(selectinload(Invoice.line_items))
                          .where(Invoice.document_id == doc_id)).all()

    a_list, b_list = invs(body.document_a), invs(body.document_b)
    b_by_no = {}
    for b in b_list:
        if b.invoice_number:
            b_by_no.setdefault(b.invoice_number.lower(), b)
    matched, mismatched, only_a = [], [], []
    seen_b = set()
    for a in a_list:
        b = b_by_no.get((a.invoice_number or "").lower())
        if b is None:
            only_a.append(a.invoice_number)
            continue
        seen_b.add(b.id)
        diffs = compare_invoices(a, b)
        (mismatched if diffs else matched).append({"invoice_number": a.invoice_number, "invoice_a": str(a.id),
                                                   "invoice_b": str(b.id), "differences": diffs})
    only_b = [b.invoice_number for b in b_list if b.id not in seen_b]
    return {"document_a": docs[body.document_a].filename, "document_b": docs[body.document_b].filename,
            "matched": matched, "mismatched": mismatched, "only_in_a": only_a, "only_in_b": only_b,
            "summary": {"matched": len(matched), "mismatched": len(mismatched), "only_in_a": len(only_a),
                        "only_in_b": len(only_b)}}
