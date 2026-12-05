"""Spreadsheet (XLSX / XLS / CSV) parsing.

Every sheet is rendered to text (for search and for LLM fallback) and, when the sheet
is tabular invoice data, parsed deterministically: the header row is detected, columns
are mapped to canonical fields with a synonym list + fuzzy matching, and rows are grouped
into invoices by invoice number. Deterministic parsing is exact and needs no LLM.
"""
import io
import logging
from dataclasses import dataclass, field

import pandas as pd
from rapidfuzz import fuzz, process

from app.extraction.normalize import (clean_text, normalize_currency, normalize_invoice_number, parse_amount,
                                      parse_date)
from app.extraction.schema import ExtractedInvoice, ExtractedLineItem, FieldMeta, HEADER_FIELDS
from app.pipeline.pdf import CorruptedFileError

log = logging.getLogger(__name__)

COLUMN_SYNONYMS: dict[str, list[str]] = {
    "invoice_number": ["invoice number", "invoice no", "invoice #", "invoice id", "inv no", "inv #", "bill no",
                       "invoice", "document number", "reference", "ref no"],
    "invoice_date": ["invoice date", "date", "bill date", "issue date", "document date", "inv date"],
    "supplier_name": ["supplier", "supplier name", "vendor", "vendor name", "seller", "from", "issuer", "company"],
    "customer_name": ["customer", "customer name", "client", "client name", "bill to", "buyer", "sold to"],
    "subtotal": ["subtotal", "sub total", "net amount", "net", "amount before tax", "taxable amount"],
    "tax": ["tax", "vat", "gst", "tax amount", "vat amount", "sales tax"],
    "total": ["total", "grand total", "total amount", "amount due", "invoice total", "gross amount", "total due"],
    "currency": ["currency", "curr", "ccy"],
    "description": ["description", "item", "item description", "product", "service", "details", "particulars"],
    "quantity": ["quantity", "qty", "units", "count"],
    "unit_price": ["unit price", "price", "rate", "unit cost", "price per unit"],
    "amount": ["amount", "line total", "line amount", "extended price", "item total", "value"],
}
_ALL_SYNONYMS = [(syn, canon) for canon, syns in COLUMN_SYNONYMS.items() for syn in syns]


@dataclass
class SheetResult:
    index: int
    name: str
    text: str
    invoices: list[ExtractedInvoice] = field(default_factory=list)
    column_map: dict[str, str] = field(default_factory=dict)
    rows: int = 0
    error: str | None = None


def map_header(header: str) -> tuple[str | None, float]:
    h = " ".join(str(header).lower().replace("_", " ").replace(".", " ").split())
    if not h or h.startswith("unnamed"):
        return None, 0.0
    for syn, canon in _ALL_SYNONYMS:
        if h == syn:
            return canon, 100.0
    best = process.extractOne(h, [s for s, _ in _ALL_SYNONYMS], scorer=fuzz.token_sort_ratio)
    if best and best[1] >= 85:
        return _ALL_SYNONYMS[best[2]][1], best[1]
    return None, 0.0


def map_columns(headers: list) -> dict[str, str]:
    """Return {canonical_field: original_header}, best match wins per field."""
    scored: dict[str, tuple[str, float]] = {}
    for h in headers:
        canon, score = map_header(h)
        if canon and (canon not in scored or score > scored[canon][1]):
            scored[canon] = (h, score)
    return {c: h for c, (h, _) in scored.items()}


def _find_header_row(raw: pd.DataFrame, max_scan: int = 15) -> int | None:
    best_row, best_hits = None, 0
    for i in range(min(max_scan, len(raw))):
        hits = sum(1 for v in raw.iloc[i].tolist() if isinstance(v, str) and map_header(v)[0])
        if hits > best_hits:
            best_row, best_hits = i, hits
    return best_row if best_hits >= 2 else None


def _sheet_text(raw: pd.DataFrame, limit_rows: int = 2000) -> str:
    lines = []
    for _, row in raw.head(limit_rows).iterrows():
        cells = [str(v).strip() for v in row.tolist() if pd.notna(v) and str(v).strip()]
        if cells:
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _rows_to_invoices(df: pd.DataFrame, cmap: dict[str, str], sheet_name: str,
                      header_row: int) -> list[ExtractedInvoice]:
    inv_col = cmap.get("invoice_number")
    if inv_col is None:
        return []
    df = df.copy()
    df["_inv"] = df[inv_col].map(normalize_invoice_number)
    # rows without an invoice number continue the previous invoice (merged-cell style sheets)
    df["_inv"] = df["_inv"].ffill()
    df = df[df["_inv"].notna()]
    invoices: list[ExtractedInvoice] = []
    for inv_no, group in df.groupby("_inv", sort=False):
        inv = ExtractedInvoice(method="sheet")
        first_row = int(group.index.min()) + header_row + 2
        last_row = int(group.index.max()) + header_row + 2
        inv.source_ref = f"{sheet_name} rows {first_row}-{last_row}"
        inv.invoice_number = inv_no
        inv.meta["invoice_number"] = FieldMeta(1.0, f"{inv_col}={inv_no}", True)

        def first_value(canon):
            col = cmap.get(canon)
            if col is None:
                return None, None
            vals = [v for v in group[col].tolist() if pd.notna(v) and str(v).strip() != ""]
            return (vals[0], col) if vals else (None, col)

        parsers = {"invoice_date": parse_date, "supplier_name": clean_text, "customer_name": clean_text,
                   "currency": normalize_currency}
        for canon, parser in parsers.items():
            raw_v, col = first_value(canon)
            val = parser(raw_v) if raw_v is not None else None
            setattr(inv, canon, val)
            if val is not None:
                inv.meta[canon] = FieldMeta(1.0, f"{col}={raw_v}", True)

        has_items = "description" in cmap or "quantity" in cmap or "unit_price" in cmap
        if has_items:
            for _, r in group.iterrows():
                li = ExtractedLineItem(
                    description=clean_text(r.get(cmap["description"])) if "description" in cmap else None,
                    quantity=parse_amount(r.get(cmap["quantity"])) if "quantity" in cmap else None,
                    unit_price=parse_amount(r.get(cmap["unit_price"])) if "unit_price" in cmap else None,
                    amount=parse_amount(r.get(cmap["amount"])) if "amount" in cmap else None,
                )
                if any(v is not None for v in (li.description, li.quantity, li.unit_price, li.amount)):
                    inv.line_items.append(li)

        for canon in ("subtotal", "tax", "total"):
            raw_v, col = first_value(canon)
            val = parse_amount(raw_v)
            setattr(inv, canon, val)
            if val is not None:
                inv.meta[canon] = FieldMeta(1.0, f"{col}={raw_v}", True)
        # A ledger-style sheet with only an "amount" column per invoice row: amount is the total
        if inv.total is None and not has_items and "amount" in cmap:
            raw_v, col = first_value("amount")
            inv.total = parse_amount(raw_v)
            if inv.total is not None:
                inv.meta["total"] = FieldMeta(0.9, f"{col}={raw_v}", True)
        for f in HEADER_FIELDS:
            inv.meta.setdefault(f, FieldMeta(0.0, None, False))
        invoices.append(inv)
    return invoices


def _read_sheets(path: str, file_type: str) -> dict[str, pd.DataFrame]:
    try:
        if file_type == "csv":
            with open(path, "rb") as fh:
                data = fh.read()
            for enc in ("utf-8-sig", "cp1252", "latin-1"):
                try:
                    text = data.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            df = pd.read_csv(io.StringIO(text), header=None, sep=None, engine="python", dtype=object,
                             skip_blank_lines=True, on_bad_lines="warn")
            return {"CSV": df}
        engine = "openpyxl" if file_type == "xlsx" else "xlrd"
        return pd.read_excel(path, sheet_name=None, header=None, engine=engine, dtype=object)
    except Exception as exc:  # noqa: BLE001
        raise CorruptedFileError(f"Unreadable {file_type.upper()} file: {exc}") from exc


def parse_spreadsheet(path: str, file_type: str) -> list[SheetResult]:
    sheets = _read_sheets(path, file_type)
    results: list[SheetResult] = []
    for idx, (name, raw) in enumerate(sheets.items(), start=1):
        raw = raw.dropna(how="all").dropna(axis=1, how="all")
        res = SheetResult(index=idx, name=str(name), text=_sheet_text(raw), rows=len(raw))
        if raw.empty:
            res.error = "empty sheet"
            results.append(res)
            continue
        try:
            raw = raw.reset_index(drop=True)
            header_row = _find_header_row(raw)
            if header_row is not None:
                headers = [str(h).strip() if pd.notna(h) else f"col{i}" for i, h in enumerate(raw.iloc[header_row])]
                df = raw.iloc[header_row + 1:].copy()
                df.columns = headers
                df = df.reset_index(drop=True)
                res.column_map = map_columns(headers)
                res.invoices = _rows_to_invoices(df, res.column_map, res.name, header_row)
        except Exception as exc:  # noqa: BLE001 - keep the text, flag the sheet
            log.exception("sheet %s parse failed", name)
            res.error = str(exc)[:500]
        results.append(res)
    return results
