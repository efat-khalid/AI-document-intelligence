"""Deterministic validation rules (never delegated to the LLM). All arithmetic uses Decimal."""
from dataclasses import dataclass, field as dc_field
from datetime import date, timedelta
from decimal import Decimal

from app.config import get_settings
from app.extraction.normalize import ISO_CURRENCIES
from app.extraction.schema import HEADER_FIELDS, REQUIRED_FIELDS


@dataclass
class Issue:
    code: str
    severity: str            # error | warning | info
    message: str
    field: str | None = None
    details: dict = dc_field(default_factory=dict)
    related_invoice_id: object = None


def _tol(n_terms: int = 1) -> Decimal:
    base = Decimal(get_settings().amount_tolerance)
    return base + Decimal("0.01") * max(0, n_terms - 1)   # allow per-line rounding


def _s(d: Decimal | None) -> str | None:
    return None if d is None else str(d.quantize(Decimal("0.01")))


def validate_invoice(inv, field_meta: dict | None = None, notes: list[str] | None = None,
                     today: date | None = None) -> list[Issue]:
    """inv: any object with invoice attributes + line_items (ExtractedInvoice or ORM Invoice)."""
    s = get_settings()
    today = today or date.today()
    issues: list[Issue] = []
    field_meta = field_meta or {}

    # 1. Missing fields
    for f in HEADER_FIELDS:
        if getattr(inv, f) is None:
            required = f in REQUIRED_FIELDS
            issues.append(Issue("MISSING_FIELD", "error" if required else "warning",
                                f"{f.replace('_', ' ').capitalize()} is missing", f))

    sub, tax, total = inv.subtotal, inv.tax, inv.total

    # 2. Numeric sanity
    for f in ("subtotal", "tax", "total"):
        v = getattr(inv, f)
        if v is None:
            continue
        if v < 0:
            issues.append(Issue("NEGATIVE_AMOUNT", "warning", f"{f} is negative ({_s(v)}) - credit note?", f))
        if abs(v) >= Decimal("1000000000"):
            issues.append(Issue("UNREALISTIC_AMOUNT", "warning", f"{f} is unusually large ({_s(v)})", f))
    if total is not None and total == 0:
        issues.append(Issue("ZERO_TOTAL", "warning", "Total amount is zero", "total"))
    if sub is not None and tax is not None and sub > 0:
        if tax > sub:
            issues.append(Issue("TAX_EXCEEDS_SUBTOTAL", "error", f"Tax {_s(tax)} is larger than subtotal {_s(sub)}",
                                "tax"))
        elif tax / sub > Decimal("0.35"):
            issues.append(Issue("UNUSUAL_TAX_RATE", "warning",
                                f"Tax rate {(tax / sub * 100):.1f}% is unusually high", "tax"))

    # 3. Subtotal + tax = total
    if sub is not None and tax is not None and total is not None:
        diff = (sub + tax) - total
        if abs(diff) > _tol(2):
            issues.append(Issue("TOTAL_MISMATCH", "error",
                                f"Subtotal {_s(sub)} + tax {_s(tax)} = {_s(sub + tax)}, but total is {_s(total)}",
                                "total", {"expected": _s(sub + tax), "actual": _s(total), "difference": _s(diff)}))
    elif sub is not None and tax is None and total is not None and abs(sub - total) > _tol():
        issues.append(Issue("TOTAL_MISMATCH", "warning",
                            f"Subtotal {_s(sub)} differs from total {_s(total)} and no tax is shown", "total"))

    # 4. Line items
    items = list(inv.line_items or [])
    for i, li in enumerate(items, start=1):
        if li.quantity is not None and li.unit_price is not None and li.amount is not None:
            expected = li.quantity * li.unit_price
            if abs(expected - li.amount) > _tol():
                issues.append(Issue("LINE_ITEM_MISMATCH", "error",
                                    f"Line {i} '{li.description or ''}': {li.quantity} x {_s(li.unit_price)} = "
                                    f"{_s(expected)}, but amount is {_s(li.amount)}", "line_items",
                                    {"line": i, "expected": _s(expected), "actual": _s(li.amount)}))
        if li.amount is not None and li.amount < 0:
            issues.append(Issue("NEGATIVE_AMOUNT", "warning", f"Line {i} has a negative amount (discount?)",
                                "line_items", {"line": i}))
    amounts = [li.amount for li in items if li.amount is not None]
    if items and len(amounts) == len(items):
        items_sum = sum(amounts, Decimal("0"))
        target, target_name = (sub, "subtotal") if sub is not None else \
            ((total, "total") if tax is None or tax == 0 else (None, None))
        if target is not None and abs(items_sum - target) > _tol(len(items)):
            issues.append(Issue("LINE_ITEMS_SUM_MISMATCH", "error",
                                f"Line items add up to {_s(items_sum)}, but {target_name} is {_s(target)}",
                                target_name, {"items_sum": _s(items_sum), target_name: _s(target),
                                              "difference": _s(items_sum - target)}))
    elif items and amounts:
        issues.append(Issue("LINE_ITEMS_INCOMPLETE", "warning",
                            f"{len(items) - len(amounts)} of {len(items)} line items have no amount", "line_items"))

    # 5. Dates & currency
    if inv.invoice_date is not None:
        if inv.invoice_date > today + timedelta(days=1):
            issues.append(Issue("FUTURE_DATE", "warning", f"Invoice date {inv.invoice_date} is in the future",
                                "invoice_date"))
        elif inv.invoice_date < today - timedelta(days=365 * 10):
            issues.append(Issue("OLD_DATE", "warning", f"Invoice date {inv.invoice_date} is over 10 years old",
                                "invoice_date"))
    if inv.currency is not None and inv.currency not in ISO_CURRENCIES:
        issues.append(Issue("INVALID_CURRENCY", "warning", f"Currency '{inv.currency}' is not a known ISO code",
                            "currency"))

    # 6. Extraction quality
    for f, m in field_meta.items():
        conf = m.get("confidence") if isinstance(m, dict) else getattr(m, "confidence", None)
        if getattr(inv, f, None) is not None and conf is not None and conf < s.review_confidence_threshold:
            issues.append(Issue("LOW_CONFIDENCE", "warning", f"{f} extracted with low confidence ({conf:.2f})", f,
                                {"confidence": conf}))
    for note in notes or []:
        issues.append(Issue("UNVERIFIED_VALUE", "warning", note, note.split(":")[0] if ":" in note else None))
    return issues


REVIEW_WARNINGS = {"LOW_CONFIDENCE", "UNVERIFIED_VALUE", "DUPLICATE_INVOICE", "POSSIBLE_DUPLICATE",
                   "TOTAL_MISMATCH", "FUTURE_DATE", "UNUSUAL_TAX_RATE", "ZERO_TOTAL", "LINE_ITEMS_INCOMPLETE"}


def needs_review(issues: list) -> bool:
    """Any error, or a warning that indicates the data may be wrong (not merely incomplete)."""
    return any(i.severity == "error" or (i.severity == "warning" and i.code in REVIEW_WARNINGS) for i in issues)
