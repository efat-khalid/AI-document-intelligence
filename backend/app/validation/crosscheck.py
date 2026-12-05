"""Duplicate detection and cross-document verification (PDF↔PDF, PDF↔Excel/CSV).

Policy:
* Same invoice key (normalised supplier + invoice number) in two *documents of the same
  family* (both PDF/image, or both spreadsheets) → DUPLICATE_INVOICE (possible double entry).
* Same key across families (a PDF invoice and a spreadsheet ledger row) → cross-verification:
  every shared field is compared; differences produce CROSS_MISMATCH errors, a full match
  produces a CROSS_VERIFIED info record.
* Same supplier + date + total but a different invoice number → POSSIBLE_DUPLICATE warning.
"""
from decimal import Decimal

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.extraction.normalize import norm_key
from app.models import Document, Invoice
from app.validation.rules import Issue

COMPARE_FIELDS = ["invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]


def dedupe_key(inv) -> str | None:
    if not inv.invoice_number:
        return None
    return f"{norm_key(inv.supplier_name)}|{norm_key(inv.invoice_number)}"


def _family(file_type: str) -> str:
    return "sheet" if file_type in ("xlsx", "xls", "csv") else "doc"


def _equal(field: str, a, b) -> bool:
    if a is None or b is None:
        return True  # nothing to compare
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return abs(Decimal(a) - Decimal(b)) <= Decimal("0.02")
    if field in ("supplier_name", "customer_name"):
        return norm_key(a) == norm_key(b) or fuzz.token_set_ratio(str(a).lower(), str(b).lower()) >= 90
    return a == b


def compare_invoices(a, b) -> list[dict]:
    """Field-level differences between two invoices (fields missing on either side are skipped)."""
    diffs = []
    for f in COMPARE_FIELDS:
        va, vb = getattr(a, f), getattr(b, f)
        if not _equal(f, va, vb):
            diffs.append({"field": f, "a": None if va is None else str(va), "b": None if vb is None else str(vb)})
    a_items = [li for li in a.line_items if li.amount is not None]
    b_items = [li for li in b.line_items if li.amount is not None]
    if a_items and b_items:
        sa, sb = sum(li.amount for li in a_items), sum(li.amount for li in b_items)
        if len(a_items) != len(b_items) or abs(sa - sb) > Decimal("0.02"):
            diffs.append({"field": "line_items", "a": f"{len(a_items)} items / {sa}",
                          "b": f"{len(b_items)} items / {sb}"})
    return diffs


def find_cross_issues(db: Session, inv: Invoice) -> list[Issue]:
    issues: list[Issue] = []
    my_doc: Document = inv.document
    my_family = _family(my_doc.file_type)

    candidates: list[Invoice] = []
    if inv.dedupe_key:
        candidates = list(db.scalars(
            select(Invoice).options(selectinload(Invoice.line_items), selectinload(Invoice.document))
            .where(Invoice.dedupe_key == inv.dedupe_key, Invoice.id != inv.id)))
    # fallback match when supplier differs slightly: same invoice number, similar supplier
    if inv.invoice_number:
        for other in db.scalars(
                select(Invoice).options(selectinload(Invoice.line_items), selectinload(Invoice.document))
                .where(Invoice.invoice_number == inv.invoice_number, Invoice.id != inv.id)):
            if other not in candidates and (not inv.supplier_name or not other.supplier_name or
                                            fuzz.token_set_ratio(inv.supplier_name.lower(),
                                                                 other.supplier_name.lower()) >= 80):
                candidates.append(other)

    for other in candidates:
        same_doc = other.document_id == inv.document_id
        other_family = _family(other.document.file_type)
        ref = {"other_document": other.document.filename, "other_document_id": str(other.document_id),
               "other_source": other.source_ref}
        if my_family == other_family:
            issues.append(Issue("DUPLICATE_INVOICE", "error",
                                f"Invoice {inv.invoice_number} also appears in "
                                f"{'this document' if same_doc else other.document.filename} ({other.source_ref})",
                                "invoice_number", ref, other.id))
            diffs = compare_invoices(inv, other)
            if diffs:
                issues.append(Issue("CROSS_MISMATCH", "error",
                                    f"Copies of invoice {inv.invoice_number} disagree on "
                                    f"{', '.join(d['field'] for d in diffs)}", diffs[0]["field"],
                                    {**ref, "differences": diffs, "check": "doc-doc" if my_family == "doc"
                                     else "sheet-sheet"}, other.id))
        else:
            diffs = compare_invoices(inv, other)
            check = "pdf-excel"
            if diffs:
                issues.append(Issue("CROSS_MISMATCH", "error",
                                    f"Invoice {inv.invoice_number} differs from {other.document.filename} on "
                                    f"{', '.join(d['field'] for d in diffs)}", diffs[0]["field"],
                                    {**ref, "differences": diffs, "check": check}, other.id))
            else:
                issues.append(Issue("CROSS_VERIFIED", "info",
                                    f"Invoice {inv.invoice_number} matches {other.document.filename} "
                                    f"({other.source_ref})", None, {**ref, "check": check}, other.id))

    # near-duplicates with a different invoice number
    if inv.supplier_name and inv.total is not None and inv.invoice_date is not None:
        for other in db.scalars(select(Invoice).options(selectinload(Invoice.document)).where(
                Invoice.id != inv.id, Invoice.total == inv.total, Invoice.invoice_date == inv.invoice_date)):
            if other in candidates or other.invoice_number == inv.invoice_number:
                continue
            if other.supplier_name and norm_key(other.supplier_name) == norm_key(inv.supplier_name):
                issues.append(Issue("POSSIBLE_DUPLICATE", "warning",
                                    f"Same supplier, date and total as invoice {other.invoice_number} in "
                                    f"{other.document.filename}", "invoice_number",
                                    {"other_document_id": str(other.document_id)}, other.id))
    return issues
