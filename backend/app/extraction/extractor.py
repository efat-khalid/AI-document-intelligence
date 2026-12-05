"""Invoice extraction: LLM (or heuristic) → normalisation → evidence verification.

Anti-hallucination guarantee: a value is only kept if the evidence quoted for it can be
found in the source text AND the evidence actually contains that value. Otherwise the
value is set to null and a note is recorded (surfaced as a validation warning).
"""
import logging
import re

from rapidfuzz import fuzz

from app.config import get_settings
from app.extraction.heuristic import heuristic_extract
from app.extraction.llm import LLMClient, LLMError
from app.extraction.normalize import (clean_text, normalize_currency, normalize_invoice_number, parse_amount,
                                      parse_date)
from app.extraction.prompts import EXTRACTION_SYSTEM, EXTRACTION_USER_TEMPLATE
from app.extraction.schema import ExtractedInvoice, ExtractedLineItem, FieldMeta, HEADER_FIELDS, MONEY_FIELDS

log = logging.getLogger(__name__)

_PARSERS = {
    "invoice_number": normalize_invoice_number,
    "invoice_date": parse_date,
    "supplier_name": clean_text,
    "customer_name": clean_text,
    "subtotal": parse_amount,
    "tax": parse_amount,
    "total": parse_amount,
    "currency": normalize_currency,
}


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def evidence_in_text(evidence: str | None, text_squashed: str) -> float:
    """Return a match score 0..1 for the evidence inside the source text (fuzzy for OCR noise)."""
    if not evidence:
        return 0.0
    ev = _squash(evidence)
    if not ev:
        return 0.0
    if ev in text_squashed:
        return 1.0
    if len(ev) < 4:
        return 0.0
    score = fuzz.partial_ratio(ev, text_squashed) / 100.0
    return score if score >= 0.9 else 0.0


def _numbers_in(s: str) -> list:
    out = []
    for raw in re.findall(r"\(?-?\d[\d,.]*\d\)?|\d", s or ""):
        v = parse_amount(raw.strip())
        if v is not None:
            out.append(v)
    return out


def value_supported(field: str, value, evidence: str) -> bool:
    """Check the evidence actually contains the value (prevents 'right quote, wrong number')."""
    if value is None:
        return True
    if field in MONEY_FIELDS:
        return any(abs(n - value) < 0.005 for n in _numbers_in(evidence))
    if field == "invoice_date":
        compact = re.sub(r"[^0-9a-z]", "", evidence.lower())
        return str(value.day) in compact and (str(value.year) in compact or str(value.year)[2:] in compact)
    if field == "currency":
        return True  # symbols map to codes; evidence presence is enough
    return fuzz.partial_ratio(_squash(str(value)), _squash(evidence)) >= 85


def verify_against_source(inv: ExtractedInvoice, source_text: str) -> ExtractedInvoice:
    text_sq = _squash(source_text)
    for f in HEADER_FIELDS:
        value = getattr(inv, f)
        meta = inv.meta.get(f) or FieldMeta()
        if value is None:
            inv.meta[f] = FieldMeta(0.0, meta.evidence, False)
            continue
        match = evidence_in_text(meta.evidence, text_sq)
        supported = match > 0 and value_supported(f, value, meta.evidence or "")
        if not supported:
            inv.notes.append(f"{f}: value '{value}' rejected - evidence not found in document")
            setattr(inv, f, None)
            inv.meta[f] = FieldMeta(0.0, meta.evidence, False)
        else:
            inv.meta[f] = FieldMeta(round(min(meta.confidence, 1.0) * match, 3), meta.evidence, True)
    kept: list[ExtractedLineItem] = []
    nums = _numbers_in(source_text) if inv.line_items else []
    for li in inv.line_items:
        for attr in ("quantity", "unit_price", "amount"):
            v = getattr(li, attr)
            if v is not None and not any(abs(n - v) < 0.005 for n in nums):
                inv.notes.append(f"line item '{li.description}': {attr} {v} not found in document")
                setattr(li, attr, None)
        if li.description and evidence_in_text(li.description, text_sq) == 0:
            if fuzz.partial_ratio(_squash(li.description), text_sq) < 80:
                inv.notes.append(f"line item description '{li.description}' not found in document")
                li.description = None
        # an item survives only if its description or its amount is grounded in the document
        # (a bare quantity like "1" appears in almost any text and proves nothing)
        if li.description is not None or li.amount is not None:
            kept.append(li)
        else:
            inv.notes.append("line item dropped - not found in document")
    inv.line_items = kept
    return inv


def _from_llm_json(data: dict, method: str) -> ExtractedInvoice:
    inv = ExtractedInvoice(method=method)
    fields = data.get("fields") or {}
    for f in HEADER_FIELDS:
        entry = fields.get(f) or {}
        if not isinstance(entry, dict):
            entry = {"value": entry, "confidence": 0.5, "evidence": None}
        raw = entry.get("value")
        value = _PARSERS[f](raw) if raw not in (None, "", "null") else None
        try:
            conf = float(entry.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        setattr(inv, f, value)
        inv.meta[f] = FieldMeta(max(0.0, min(conf, 1.0)), entry.get("evidence"), False)
    for item in data.get("line_items") or []:
        if not isinstance(item, dict):
            continue
        inv.line_items.append(ExtractedLineItem(
            description=clean_text(item.get("description")),
            quantity=parse_amount(item.get("quantity")),
            unit_price=parse_amount(item.get("unit_price")),
            amount=parse_amount(item.get("amount")),
        ))
    if data.get("is_invoice") is False:
        inv.notes.append("model reports this text is not an invoice")
    return inv


def extract_invoice(text: str, source: str = "", client: LLMClient | None = None) -> ExtractedInvoice:
    s = get_settings()
    provider = client.provider if client else s.llm_provider
    budget = s.llm_max_chars
    if provider == "heuristic":
        inv = heuristic_extract(text)
    else:
        client = client or LLMClient()
        clipped = text if len(text) <= budget else text[: budget // 2] + "\n...[truncated]...\n" + text[-budget // 2:]
        try:
            data = client.complete_json(EXTRACTION_SYSTEM,
                                        EXTRACTION_USER_TEMPLATE.format(source=source or "unknown", text=clipped))
            inv = _from_llm_json(data, client.name)
        except LLMError as exc:
            log.warning("LLM extraction failed, using heuristic fallback: %s", exc)
            inv = heuristic_extract(text)
            inv.method = "heuristic-fallback"
            inv.notes.append(f"LLM unavailable ({str(exc)[:120]}); rule-based fallback used")
    return verify_against_source(inv, text)
