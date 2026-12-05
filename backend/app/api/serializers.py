from decimal import Decimal

from app.models import Document, Invoice


def _money(v: Decimal | None) -> str | None:
    return None if v is None else format(v.quantize(Decimal("0.01")), "f")


def document_out(d: Document, events: bool = False) -> dict:
    out = {
        "id": str(d.id), "filename": d.filename, "file_type": d.file_type, "mime_type": d.mime_type,
        "size_bytes": d.size_bytes, "sha256": d.sha256, "status": d.status, "progress": round(d.progress or 0, 1),
        "page_count": d.page_count, "pages_done": d.pages_done, "error": d.error, "attempts": d.attempts,
        "duplicate_of": str(d.duplicate_of) if d.duplicate_of else None, "processing_ms": d.processing_ms,
        "sheets": (d.meta or {}).get("sheets"),
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }
    if events:
        out["events"] = [{"stage": e.stage, "status": e.status, "message": e.message, "duration_ms": e.duration_ms,
                          "at": e.created_at.isoformat()} for e in d.events]
    return out


def invoice_out(i: Invoice, full: bool = True) -> dict:
    meta = {k: v for k, v in (i.field_meta or {}).items() if not k.startswith("_")}
    out = {
        "id": str(i.id), "document_id": str(i.document_id), "source_ref": i.source_ref,
        "page_start": i.page_start, "page_end": i.page_end,
        "invoice_number": i.invoice_number,
        "invoice_date": i.invoice_date.isoformat() if i.invoice_date else None,
        "supplier_name": i.supplier_name, "customer_name": i.customer_name,
        "subtotal": _money(i.subtotal), "tax": _money(i.tax), "total": _money(i.total), "currency": i.currency,
        "review_status": i.review_status, "extraction_method": i.extraction_method,
    }
    if full:
        out["field_meta"] = meta
        out["line_items"] = [{"id": li.id, "description": li.description,
                              "quantity": None if li.quantity is None else format(li.quantity.normalize(), "f"),
                              "unit_price": _money(li.unit_price), "amount": _money(li.amount)}
                             for li in i.line_items]
        out["issues"] = [{"id": v.id, "code": v.code, "severity": v.severity, "field": v.field,
                          "message": v.message, "details": v.details,
                          "related_invoice_id": str(v.related_invoice_id) if v.related_invoice_id else None}
                         for v in sorted(i.issues, key=lambda v: {"error": 0, "warning": 1}.get(v.severity, 2))]
        out["corrections"] = [{"field": c.field, "old_value": c.old_value, "new_value": c.new_value,
                               "by": c.corrected_by, "at": c.created_at.isoformat()} for c in i.corrections]
    else:
        out["error_count"] = sum(1 for v in i.issues if v.severity == "error")
        out["warning_count"] = sum(1 for v in i.issues if v.severity == "warning")
    return out
