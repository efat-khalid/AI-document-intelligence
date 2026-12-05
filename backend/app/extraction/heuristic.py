"""Rule-based (regex/layout) extractor.

Used when no LLM is configured (LLM_PROVIDER=heuristic) and as a fallback when the LLM call fails.
Like the LLM path, it only returns values it can point at in the text.
"""
import re

from app.extraction.normalize import (clean_text, normalize_currency, normalize_invoice_number, parse_amount,
                                      parse_date)
from app.extraction.schema import ExtractedInvoice, ExtractedLineItem, FieldMeta, HEADER_FIELDS
from app.pipeline.segment import INVOICE_NO_RE

CONF = 0.75   # fixed prior confidence for rule-based matches (labelled match = CONF+0.1)
AMOUNT_RE = re.compile(r"(?<![\w.])(\(?-?\s*(?:[$€£¥₹৳]\s*)?\d[\d,]*(?:\.\d{1,2})?\)?)(?![\w%])")
DATE_PAT = (r"(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
            r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9},?\s+\d{4}|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})")
DATE_LABEL_RE = re.compile(r"(?:invoice\s+date|date\s+of\s+issue|issue\s+date|bill\s+date|dated?)\s*[:.]?\s*"
                           + DATE_PAT, re.IGNORECASE)
ANY_DATE_RE = re.compile(DATE_PAT)
SUPPLIER_LABEL_RE = re.compile(r"^\s*(?:from|supplier|vendor|seller|issued\s+by|billed\s+by)\s*[:\-]\s*(.*)$",
                               re.IGNORECASE | re.MULTILINE)
CUSTOMER_LABEL_RE = re.compile(r"^\s*(?:bill(?:ed)?\s+to|customer|client|sold\s+to|invoice\s+to|buyer)\s*[:\-]?\s*(.*)$",
                               re.IGNORECASE | re.MULTILINE)
CODE_RE = re.compile(r"\b(USD|EUR|GBP|BDT|INR|JPY|CAD|AUD|CHF|SGD|AED|CNY|PKR)\b")
SKIP_SUPPLIER = re.compile(r"^(tax\s+)?invoice\b|^page\s+\d|^receipt\b|^bill\b|^\d", re.IGNORECASE)
TRAILING_TITLE = re.compile(r"\s+(tax\s+invoice|invoice|bill|receipt|statement(\s+of\s+charges)?)\s*$", re.IGNORECASE)
LINE_ITEM_RE = re.compile(
    r"^\s*(?P<desc>[A-Za-z][^\n]*?[A-Za-z)\]])\s+(?P<qty>\d+(?:\.\d+)?)\s+(?:[A-Z]{3}\s*|[$€£¥₹৳]\s*)?"
    r"(?P<price>\d[\d,]*\.\d{2})\s+(?:[A-Z]{3}\s*|[$€£¥₹৳]\s*)?(?P<amount>\d[\d,]*\.\d{2})\s*$",
    re.MULTILINE)


def _last_amount(line: str):
    nums = [m.group(1) for m in AMOUNT_RE.finditer(line)]
    nums = [n for n in nums if re.search(r"\d", n)]
    return (parse_amount(nums[-1]), nums[-1]) if nums else (None, None)


def _amount_after_label(lines: list[str], patterns: list[str], exclude: str | None = None):
    for pat in patterns:
        rx = re.compile(pat, re.IGNORECASE)
        for i, line in enumerate(lines):
            if rx.search(line) and not (exclude and re.search(exclude, line, re.IGNORECASE)):
                # amount on the same line, after the label
                tail = line[rx.search(line).end():]
                tail = re.sub(r"\(\s*\d+(?:\.\d+)?\s*%\s*\)|\d+(?:\.\d+)?\s*%", "", tail)  # drop "(15%)"
                val, raw = _last_amount(tail)
                if val is not None:
                    return val, line.strip()
                if i + 1 < len(lines):  # label and value on separate lines (OCR / table layouts)
                    val, raw = _last_amount(lines[i + 1])
                    if val is not None and len(lines[i + 1].strip()) < 25:
                        return val, f"{line.strip()} {lines[i + 1].strip()}"
    return None, None


def _value_after_label(text: str, rx: re.Pattern) -> tuple[str | None, str | None]:
    m = rx.search(text)
    if not m:
        return None, None
    same_line = clean_text(m.group(1))
    if same_line:
        return same_line, m.group(0).strip()
    rest = text[m.end():].lstrip("\n").splitlines()
    for nxt in rest[:2]:
        val = clean_text(nxt)
        if val:
            return val, f"{m.group(0).strip()}\n{nxt.strip()}"
    return None, None


def heuristic_extract(text: str) -> ExtractedInvoice:
    inv = ExtractedInvoice(method="heuristic")
    lines = [ln for ln in text.splitlines()]
    meta = inv.meta

    m = INVOICE_NO_RE.search(text)
    if m:
        inv.invoice_number = normalize_invoice_number(m.group(1).strip("."))
        meta["invoice_number"] = FieldMeta(CONF + 0.2, m.group(0).strip(), True)

    m = DATE_LABEL_RE.search(text)
    if m and parse_date(m.group(1)):
        inv.invoice_date = parse_date(m.group(1))
        meta["invoice_date"] = FieldMeta(CONF + 0.2, m.group(0).strip(), True)
    else:
        for dm in ANY_DATE_RE.finditer(text):
            if parse_date(dm.group(1)) and not re.search(r"due", text[max(0, dm.start() - 15):dm.start()], re.I):
                inv.invoice_date = parse_date(dm.group(1))
                meta["invoice_date"] = FieldMeta(CONF - 0.2, dm.group(0).strip(), True)
                break

    supplier, ev = _value_after_label(text, SUPPLIER_LABEL_RE)
    if supplier:
        inv.supplier_name, meta["supplier_name"] = supplier, FieldMeta(CONF + 0.1, ev, True)
    else:  # first meaningful line of the document is usually the issuer's name
        for ln in lines[:6]:
            s = clean_text(TRAILING_TITLE.sub("", ln))
            if s and not SKIP_SUPPLIER.search(s) and not re.search(r"\d{3,}|@|www\.|invoice", s, re.I):
                inv.supplier_name, meta["supplier_name"] = s, FieldMeta(CONF - 0.05, ln.strip(), True)
                break

    customer, ev = _value_after_label(text, CUSTOMER_LABEL_RE)
    if customer:
        inv.customer_name, meta["customer_name"] = customer, FieldMeta(CONF + 0.1, ev, True)

    val, ev = _amount_after_label(lines, [r"sub\s*-?\s*total", r"net\s+amount", r"amount\s+before\s+tax"])
    if val is not None:
        inv.subtotal, meta["subtotal"] = val, FieldMeta(CONF + 0.1, ev, True)
    val, ev = _amount_after_label(lines, [r"\b(?:vat|gst|sales\s+tax|tax)\b"], exclude=r"total|tax\s+(?:id|no|number)|vat\s+(?:no|reg)")
    if val is not None:
        inv.tax, meta["tax"] = val, FieldMeta(CONF + 0.1, ev, True)
    val, ev = _amount_after_label(lines, [r"grand\s+total", r"total\s+(?:amount\s+)?due", r"amount\s+due",
                                          r"balance\s+due", r"\btotal\b"], exclude=r"sub\s*-?\s*total")
    if val is not None:
        inv.total, meta["total"] = val, FieldMeta(CONF + 0.1, ev, True)

    codes = CODE_RE.findall(text)
    if codes:
        code = max(set(codes), key=codes.count)
        inv.currency, meta["currency"] = code, FieldMeta(CONF + 0.2, code, True)
    elif (tk := re.search(r"\b(Tk|Taka|Rs)\.?\s*\d", text, re.IGNORECASE)):
        inv.currency, meta["currency"] = normalize_currency(tk.group(1)), FieldMeta(CONF, tk.group(0), True)
    else:
        for sym in "$€£¥₹৳":
            if sym in text:
                inv.currency, meta["currency"] = normalize_currency(sym), FieldMeta(CONF - 0.1, sym, True)
                break

    for lm in LINE_ITEM_RE.finditer(text):
        desc = clean_text(lm.group("desc"))
        if desc and re.search(r"total|tax|vat|subtotal|balance", desc, re.I):
            continue
        inv.line_items.append(ExtractedLineItem(desc, parse_amount(lm.group("qty")),
                                                parse_amount(lm.group("price")), parse_amount(lm.group("amount"))))
    for f in HEADER_FIELDS:
        meta.setdefault(f, FieldMeta(0.0, None, False))
    return inv
