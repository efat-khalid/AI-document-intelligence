"""API / integration tests through the real FastAPI app, Postgres and inline Celery tasks."""
import io
from decimal import Decimal

import openpyxl
import pytest

from eval import generate_dataset as gen


def upload(client, *files):
    r = client.post("/api/documents", files=[("files", f) for f in files])
    assert r.status_code == 202, r.text
    return r.json()


def results(client, doc_id):
    return client.get(f"/api/documents/{doc_id}/results").json()


def test_auth_required(client):
    assert client.get("/api/documents", headers={"X-API-Key": "wrong"}).status_code == 401


def test_health(client):
    assert client.get("/health").json()["database"] is True


def test_upload_process_and_results(client, sample_pdf, sample_invoice):
    body = upload(client, ("inv.pdf", sample_pdf, "application/pdf"))
    doc_id = body["accepted"][0]["id"]
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert doc["status"] in ("completed", "needs_review") and doc["progress"] == 100
    stages = [e["stage"] for e in doc["events"]]
    assert stages[0] == "upload" and "extract" in stages and stages[-1] == "done"
    inv = results(client, doc_id)["invoices"][0]
    assert inv["invoice_number"] == sample_invoice["invoice_number"]
    assert Decimal(inv["total"]) == sample_invoice["total"]
    assert len(inv["line_items"]) == len(sample_invoice["line_items"])
    assert inv["field_meta"]["total"]["verified"] is True


def test_multiple_files_and_rejections(client, sample_pdf, scanned_png):
    body = upload(client, ("a.pdf", sample_pdf, "application/pdf"), ("scan.png", scanned_png, "image/png"),
                  ("virus.exe", b"MZ", "application/octet-stream"), ("fake.pdf", b"hello", "application/pdf"))
    assert len(body["accepted"]) == 2
    assert {r["filename"] for r in body["rejected"]} == {"virus.exe", "fake.pdf"}
    scan = next(d for d in body["accepted"] if d["filename"] == "scan.png")
    pages = client.get(f"/api/documents/{scan['id']}/pages").json()
    assert pages[0]["method"] == "ocr"


def test_corrupted_file_fails_and_can_be_reprocessed(client, sample_pdf):
    body = upload(client, ("broken.pdf", sample_pdf[:300], "application/pdf"))
    doc_id = body["accepted"][0]["id"]
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert doc["status"] == "failed" and "Unreadable PDF" in doc["error"]
    r = client.post("/api/jobs/reprocess-failed").json()
    assert doc_id in r["requeued"]
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert doc["status"] == "failed" and doc["attempts"] == 2


def test_validation_flags_total_mismatch(client, rng):
    inv = gen.make_invoice(rng, 5, error="total_mismatch")
    doc_id = upload(client, ("bad.pdf", gen.render_pdf(inv, "T1"), "application/pdf"))["accepted"][0]["id"]
    out = results(client, doc_id)["invoices"][0]
    assert out["review_status"] == "needs_review"
    assert "TOTAL_MISMATCH" in {i["code"] for i in out["issues"]}


def test_duplicate_detection(client, sample_pdf):
    a = upload(client, ("a.pdf", sample_pdf, "application/pdf"))["accepted"][0]
    b = upload(client, ("copy.pdf", sample_pdf, "application/pdf"))["accepted"][0]
    assert b["duplicate_of"] == a["id"]
    for doc in (a, b):   # both sides are flagged (peer re-validation)
        codes = {i["code"] for i in results(client, doc["id"])["invoices"][0]["issues"]}
        assert "DUPLICATE_INVOICE" in codes


def test_pdf_excel_cross_verification(client, sample_invoice, sample_pdf):
    s = sample_invoice
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Invoice No", "Invoice Date", "Supplier", "Subtotal", "Tax", "Total", "Currency"])
    ws.append([s["invoice_number"], s["invoice_date"], s["supplier_name"], float(s["subtotal"]), float(s["tax"]),
               float(s["total"] + 10), s["currency"]])
    buf = io.BytesIO()
    wb.save(buf)
    pdf_doc = upload(client, ("inv.pdf", sample_pdf, "application/pdf"))["accepted"][0]
    xl_doc = upload(client, ("ledger.xlsx", buf.getvalue(), "application/octet-stream"))["accepted"][0]
    xl_inv = results(client, xl_doc["id"])["invoices"][0]
    mism = [i for i in xl_inv["issues"] if i["code"] == "CROSS_MISMATCH"]
    assert mism and mism[0]["details"]["check"] == "pdf-excel"
    assert any(d["field"] == "total" for d in mism[0]["details"]["differences"])
    report = client.post("/api/cross-verify", json={"document_a": pdf_doc["id"], "document_b": xl_doc["id"]}).json()
    assert report["summary"]["mismatched"] == 1


def test_manual_correction_revalidates(client, rng):
    inv = gen.make_invoice(rng, 9, error="total_mismatch")
    doc_id = upload(client, ("bad.pdf", gen.render_pdf(inv, "T1"), "application/pdf"))["accepted"][0]["id"]
    out = results(client, doc_id)["invoices"][0]
    fixed_total = str(inv["subtotal"] + inv["tax"])
    r = client.patch(f"/api/invoices/{out['id']}", json={"fields": {"total": fixed_total}, "corrected_by": "tester"})
    assert r.status_code == 200
    body = r.json()
    assert "TOTAL_MISMATCH" not in {i["code"] for i in body["issues"]}
    assert body["corrections"][0]["field"] == "total" and body["corrections"][0]["by"] == "tester"
    assert body["field_meta"]["total"]["manual"] is True
    bad = client.patch(f"/api/invoices/{out['id']}", json={"fields": {"invoice_date": "not a date"}})
    assert bad.status_code == 422
    assert client.patch(f"/api/invoices/{out['id']}", json={"fields": {"hack": "x"}}).status_code == 422
    approved = client.post(f"/api/invoices/{out['id']}/approve").json()
    assert approved["review_status"] == "approved"


def test_search_keyword_semantic_and_filters(client, sample_pdf, sample_invoice):
    upload(client, ("inv.pdf", sample_pdf, "application/pdf"))
    item = sample_invoice["line_items"][0]["description"].split()[0]
    for mode in ("keyword", "semantic", "hybrid"):
        r = client.get("/api/search", params={"q": item, "mode": mode}).json()
        assert r["count"] >= 1, mode
    r = client.get("/api/search", params={"q": sample_invoice["invoice_number"], "mode": "keyword"}).json()
    assert r["results"][0]["invoice"]["invoice_number"] == sample_invoice["invoice_number"]
    r = client.get("/api/search", params={"supplier": sample_invoice["supplier_name"][:5]}).json()
    assert r["count"] == 1
    r = client.get("/api/search", params={"min_total": str(sample_invoice["total"] + 1)}).json()
    assert r["count"] == 0
    assert client.get("/api/search", params={"q": "x", "mode": "bogus"}).status_code == 422


def test_stats_and_listing(client, sample_pdf):
    upload(client, ("inv.pdf", sample_pdf, "application/pdf"))
    st = client.get("/api/jobs/stats").json()
    assert st["documents"] == 1 and st["invoices"] == 1 and st["success_rate"] == 1.0
    lst = client.get("/api/documents", params={"status": "failed"}).json()
    assert lst["total"] == 0
    assert client.get("/api/invoices").json()["total"] == 1


def test_multi_invoice_batch_pdf(client, rng):
    import pymupdf

    doc = pymupdf.open()
    truths = []
    for i in range(4):
        inv = gen.make_invoice(rng, 100 + i)
        part = pymupdf.open(stream=gen.render_pdf(inv, ["T1", "T2", "T3"][i % 3]), filetype="pdf")
        doc.insert_pdf(part)
        truths.append(inv["invoice_number"])
    doc_id = upload(client, ("batch.pdf", doc.tobytes(), "application/pdf"))["accepted"][0]["id"]
    got = [i["invoice_number"] for i in results(client, doc_id)["invoices"]]
    assert got == truths


@pytest.mark.parametrize("payload,name", [(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100, "broken.png")])
def test_corrupted_image_fails_cleanly(client, payload, name):
    doc_id = upload(client, (name, payload, "image/png"))["accepted"][0]["id"]
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert doc["status"] == "failed" and doc["error"]


def test_delete_document(client, sample_pdf):
    doc_id = upload(client, ("inv.pdf", sample_pdf, "application/pdf"))["accepted"][0]["id"]
    assert client.delete(f"/api/documents/{doc_id}").status_code == 204
    assert client.get(f"/api/documents/{doc_id}").status_code == 404
