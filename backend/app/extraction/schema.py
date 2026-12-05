"""Common in-memory representation of an extracted invoice, shared by all extractors."""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

HEADER_FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
                 "subtotal", "tax", "total", "currency"]
REQUIRED_FIELDS = ["invoice_number", "invoice_date", "supplier_name", "total"]
MONEY_FIELDS = ["subtotal", "tax", "total"]


@dataclass
class FieldMeta:
    confidence: float = 0.0
    evidence: str | None = None      # exact text the value was read from
    verified: bool = False           # evidence was found in the source text


@dataclass
class ExtractedLineItem:
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None


@dataclass
class ExtractedInvoice:
    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    currency: str | None = None
    line_items: list[ExtractedLineItem] = field(default_factory=list)
    meta: dict[str, FieldMeta] = field(default_factory=dict)
    method: str = ""
    page_start: int | None = None
    page_end: int | None = None
    source_ref: str = ""
    notes: list[str] = field(default_factory=list)   # e.g. "evidence not found for total"

    def to_dict(self) -> dict:
        def conv(v):
            if isinstance(v, Decimal):
                return str(v)
            if isinstance(v, date):
                return v.isoformat()
            return v
        return {
            **{f: conv(getattr(self, f)) for f in HEADER_FIELDS},
            "line_items": [{k: conv(getattr(li, k)) for k in ("description", "quantity", "unit_price", "amount")}
                           for li in self.line_items],
        }
