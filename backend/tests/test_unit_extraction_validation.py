"""Unit tests: extraction (heuristic, LLM with fake client, anti-hallucination), validation rules."""
from datetime import date, timedelta
from decimal import Decimal

import pymupdf

from app.extraction.extractor import extract_invoice
from app.extraction.heuristic import heuristic_extract
from app.extraction.llm import LLMError, _parse_json
from app.extraction.schema import ExtractedInvoice, ExtractedLineItem
from app.validation.rules import needs_review, validate_invoice
from eval import generate_dataset as gen


def _text(pdf_bytes):
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as d:
        return "\n".join(p.get_text("text", sort=True) for p in d)


class FakeLLM:
    provider = "fake"
    name = "llm:fake"

    def __init__(self, payload=None, fail=False):
        self.payload, self.fail = payload, fail

    def complete_json(self, system, user):
        assert "Never invent" in system
        if self.fail:
            raise LLMError("timeout")
        return self.payload


def _field(v, ev, c=0.95):
    return {"value": v, "confidence": c, "evidence": ev}


# ---------------------------------------------------------------- heuristic
def test_heuristic_on_known_layouts(sample_invoice):
    for tpl in ("T1", "T2", "T3"):
        ex = heuristic_extract(_text(gen.render_pdf(sample_invoice, tpl)))
        assert ex.invoice_number == sample_invoice["invoice_number"], tpl
        assert ex.invoice_date == sample_invoice["invoice_date"], tpl
        assert ex.total == sample_invoice["total"], tpl
        assert ex.supplier_name == sample_invoice["supplier_name"], tpl
        assert len(ex.line_items) == len(sample_invoice["line_items"]), tpl


# ---------------------------------------------------------------- LLM path
def test_llm_extraction_and_evidence_verification(sample_invoice):
    text = _text(gen.render_pdf(sample_invoice, "T1"))
    s = sample_invoice
    payload = {"is_invoice": True, "fields": {
        "invoice_number": _field(s["invoice_number"], f"Invoice No: {s['invoice_number']}"),
        "invoice_date": _field(s["invoice_date"].isoformat(), s["invoice_date"].strftime("%d/%m/%Y")),
        "supplier_name": _field(s["supplier_name"], s["supplier_name"]),
        "customer_name": _field(s["customer_name"], s["customer_name"]),
        "subtotal": _field(str(s["subtotal"]), f"{s['subtotal']:,.2f}"),
        "tax": _field(str(s["tax"]), f"{s['tax']:,.2f}"),
        # hallucinated total: evidence quoted correctly but value differs
        "total": _field("999999.99", f"{s['total']:,.2f}"),
        # hallucinated currency evidence not in document
        "currency": _field("JPY", "Yen"),
    }, "line_items": [{"description": li["description"], "quantity": str(li["quantity"]),
                       "unit_price": str(li["unit_price"]), "amount": str(li["amount"])}
                      for li in s["line_items"]] + [{"description": "Imaginary item", "quantity": 1,
                                                     "unit_price": "12345.67", "amount": "12345.67"}]}
    ex = extract_invoice(text, client=FakeLLM(payload))
    assert ex.method == "llm:fake"
    assert ex.invoice_number == s["invoice_number"] and ex.meta["invoice_number"].verified
    assert ex.subtotal == s["subtotal"]
    assert ex.total is None, "value not supported by its evidence must be rejected"
    assert ex.currency is None, "evidence not present in text must be rejected"
    assert any("total" in n for n in ex.notes) and any("currency" in n for n in ex.notes)
    assert len(ex.line_items) == len(s["line_items"]), "invented line item must be dropped"


def test_llm_null_fields_stay_null(sample_invoice):
    text = _text(gen.render_pdf(sample_invoice, "T1"))
    payload = {"fields": {"invoice_number": _field(None, None, 0)}, "line_items": []}
    ex = extract_invoice(text, client=FakeLLM(payload))
    assert ex.invoice_number is None and ex.total is None and ex.supplier_name is None


def test_llm_failure_falls_back_to_rules(sample_invoice):
    text = _text(gen.render_pdf(sample_invoice, "T1"))
    ex = extract_invoice(text, client=FakeLLM(fail=True))
    assert ex.method == "heuristic-fallback"
    assert ex.total == sample_invoice["total"]
    assert any("LLM unavailable" in n for n in ex.notes)


def test_parse_json_from_fenced_output():
    assert _parse_json('Sure:\n```json\n{"a": 1}\n```') == {"a": 1}


# ---------------------------------------------------------------- validation
def _inv(**kw):
    base = dict(invoice_number="A-1", invoice_date=date(2025, 1, 10), supplier_name="Apex", customer_name="Acme",
                subtotal=Decimal("100.00"), tax=Decimal("15.00"), total=Decimal("115.00"), currency="USD")
    base.update(kw)
    items = base.pop("line_items", [ExtractedLineItem("Paper", Decimal(2), Decimal("50.00"), Decimal("100.00"))])
    return ExtractedInvoice(**base, line_items=items)


def codes(issues):
    return {i.code for i in issues}


def test_valid_invoice_has_no_issues():
    issues = validate_invoice(_inv(), today=date(2025, 6, 1))
    assert issues == [] and not needs_review(issues)


def test_missing_required_field_is_error():
    issues = validate_invoice(_inv(invoice_number=None, customer_name=None), today=date(2025, 6, 1))
    sev = {(i.code, i.field): i.severity for i in issues}
    assert sev[("MISSING_FIELD", "invoice_number")] == "error"
    assert sev[("MISSING_FIELD", "customer_name")] == "warning"
    assert needs_review(issues)


def test_total_mismatch():
    assert "TOTAL_MISMATCH" in codes(validate_invoice(_inv(total=Decimal("120.00")), today=date(2025, 6, 1)))


def test_rounding_tolerance():
    assert "TOTAL_MISMATCH" not in codes(validate_invoice(_inv(total=Decimal("115.01")), today=date(2025, 6, 1)))


def test_line_item_math_and_sum():
    items = [ExtractedLineItem("Paper", Decimal(2), Decimal("50.00"), Decimal("90.00"))]
    c = codes(validate_invoice(_inv(line_items=items), today=date(2025, 6, 1)))
    assert {"LINE_ITEM_MISMATCH", "LINE_ITEMS_SUM_MISMATCH"} <= c


def test_numeric_sanity():
    c = codes(validate_invoice(_inv(tax=Decimal("150.00"), total=Decimal("250.00")), today=date(2025, 6, 1)))
    assert "TAX_EXCEEDS_SUBTOTAL" in c
    c = codes(validate_invoice(_inv(total=Decimal("-115.00")), today=date(2025, 6, 1)))
    assert "NEGATIVE_AMOUNT" in c


def test_future_date_and_currency():
    c = codes(validate_invoice(_inv(invoice_date=date.today() + timedelta(days=30), currency="ABC")))
    assert {"FUTURE_DATE", "INVALID_CURRENCY"} <= c


def test_low_confidence_flags_review():
    issues = validate_invoice(_inv(), field_meta={"total": {"confidence": 0.3}}, today=date(2025, 6, 1))
    assert "LOW_CONFIDENCE" in codes(issues) and needs_review(issues)


def test_llm_client_retries_rate_limit_then_succeeds(monkeypatch):
    import httpx

    from app.extraction import llm as llm_mod

    calls = {"n": 0}

    def fake_call(self, system, user):
        calls["n"] += 1
        if calls["n"] < 3:
            req = httpx.Request("POST", "https://x/chat/completions")
            raise httpx.HTTPStatusError("429", request=req,
                                        response=httpx.Response(429, headers={"retry-after": "1"}, request=req))
        return '{"fields": {}}'

    monkeypatch.setattr(llm_mod.LLMClient, "_call_openai", fake_call)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    client = llm_mod.LLMClient(provider="openai")
    assert client.complete_json("s", "u") == {"fields": {}} and calls["n"] == 3


def test_llm_client_does_not_retry_auth_errors(monkeypatch):
    import httpx
    import pytest

    from app.extraction import llm as llm_mod

    calls = {"n": 0}

    def fake_call(self, system, user):
        calls["n"] += 1
        req = httpx.Request("POST", "https://x")
        raise httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))

    monkeypatch.setattr(llm_mod.LLMClient, "_call_openai", fake_call)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    with pytest.raises(llm_mod.LLMError):
        llm_mod.LLMClient(provider="openai").complete_json("s", "u")
    assert calls["n"] == 1
