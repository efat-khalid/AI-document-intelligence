"""Generate a labelled evaluation dataset of synthetic invoices.

Ground truth is known exactly because every document is rendered from a JSON record.
Produces digital PDFs (4 layouts), degraded scans (PDF / PNG / JPG / TIFF), a multi-invoice
batch PDF, spreadsheet ledgers (XLSX / XLS / CSV) for cross-verification, a duplicate and
corrupted files.

Layout T4 deliberately uses wording the rule-based extractor was NOT written for
("Reference", "Issued on", "Vendor", "Payable"...) to measure generalisation honestly.

Usage: python eval/generate_dataset.py --out eval/dataset --seed 7
"""
import argparse
import io
import json
import os
import random
import shutil
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import cv2
import numpy as np
import pymupdf
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

SUPPLIERS = ["Apex Office Supplies Ltd", "Bluewave Logistics Inc", "Crescent Tech Solutions", "Delta Print House",
             "Evergreen Catering Co", "Fusion Electrical Works", "Granite Building Materials", "Harbor IT Services",
             "Ironclad Security LLC", "Juniper Marketing Group", "Keystone Cleaning Services", "Lumen Lighting Ltd",
             "Meridian Travel Agency", "Northstar Freight Corp", "Orchid Interiors"]
CUSTOMERS = ["Acme Retail Corp", "Brightside Hospital", "Cobalt Bank PLC", "Dynamo Manufacturing",
             "Elm Street Pharmacy", "Falcon Airlines", "Global Textiles Ltd", "Horizon University"]
ITEMS = [("A4 Copy Paper (box)", 25, 60), ("Laser Toner Cartridge", 45, 180), ("Office Chair", 80, 350),
         ("Network Switch 24-port", 150, 900), ("Consulting Hours", 40, 250), ("Delivery Charge", 10, 120),
         ("Cleaning Service (monthly)", 200, 1500), ("LED Panel Light", 15, 90), ("Catering - Lunch Buffet", 12, 40),
         ("Software License (annual)", 100, 2500), ("Steel Rebar 12mm (ton)", 600, 950), ("Printer Repair", 50, 300),
         ("Security Guard Shift", 60, 220), ("Flight Booking Fee", 20, 80), ("Marketing Campaign Design", 300, 4000),
         ("USB-C Cable", 3, 25), ("Whiteboard Markers (pack)", 4, 18), ("Cement Bag 50kg", 6, 14)]
CURRENCIES = [("USD", "$"), ("EUR", "€"), ("GBP", "£"), ("BDT", "Tk")]
TAX_RATES = [Decimal("0"), Decimal("5"), Decimal("7.5"), Decimal("10"), Decimal("15"), Decimal("20")]
Q = Decimal("0.01")


def money(d: Decimal) -> str:
    return f"{d:,.2f}"


def make_invoice(rng: random.Random, idx: int, error: str | None = None) -> dict:
    supplier = rng.choice(SUPPLIERS)
    customer = None if rng.random() < 0.1 else rng.choice(CUSTOMERS)
    fmt = rng.choice(["INV-{y}-{n:04d}", "A{n:05d}", "{y}/{n:04d}", "BL-{n:03d}-{c}"])
    inv_no = fmt.format(y=rng.choice([2024, 2025, 2026]), n=1000 + idx, c=rng.choice("XYZQ"))
    d = date(2024, 1, 1) + timedelta(days=rng.randint(0, 680))
    code, sym = rng.choice(CURRENCIES)
    items = []
    for _ in range(rng.choices([1, 2, 3, 4, 5, 6, 8, 12, 30], [3, 5, 6, 5, 4, 3, 2, 1, 1])[0]):
        name, lo, hi = rng.choice(ITEMS)
        qty = Decimal(rng.randint(1, 20))
        price = Decimal(rng.uniform(lo, hi)).quantize(Q)
        items.append({"description": name, "quantity": qty, "unit_price": price,
                      "amount": (qty * price).quantize(Q)})
    subtotal = sum((i["amount"] for i in items), Decimal(0))
    rate = rng.choice(TAX_RATES)
    tax = (subtotal * rate / 100).quantize(Q, ROUND_HALF_UP)
    total = subtotal + tax
    expected = []
    if error == "total_mismatch":
        total = total + Decimal(rng.choice([10, 25, 100, 3.5])).quantize(Q)
        expected.append("TOTAL_MISMATCH")
    if error == "line_mismatch":
        items[0]["amount"] = items[0]["amount"] + Decimal("5.00")
        expected += ["LINE_ITEM_MISMATCH", "LINE_ITEMS_SUM_MISMATCH"]
    return {"invoice_number": inv_no, "invoice_date": d, "supplier_name": supplier, "customer_name": customer,
            "subtotal": subtotal, "tax": tax, "tax_rate": rate, "total": total, "currency": code, "symbol": sym,
            "line_items": items, "expected_issues": expected}


# --------------------------------------------------------------------------- rendering
def _date_str(d: date, style: int) -> str:
    return [d.strftime("%d/%m/%Y"), d.strftime("%b %d, %Y"), d.isoformat(), d.strftime("%d %B %Y")][style]


TEMPLATES = {
    "T1": dict(title="INVOICE", no="Invoice No:", date="Invoice Date:", date_style=0, supplier_label=None,
               cust="Bill To:", sub="Subtotal", tax="Tax ({rate}%)", total="Total", cur="code"),
    "T2": dict(title="TAX INVOICE", no="Invoice #:", date="Date:", date_style=1, supplier_label="From:",
               cust="Customer:", sub="Sub-total", tax="VAT", total="Grand Total", cur="symbol"),
    "T3": dict(title="BILL", no="Bill No.", date="Dated", date_style=2, supplier_label=None,
               cust="Billed To", sub="Net Amount", tax="GST {rate}%", total="Amount Due", cur="code"),
    "T4": dict(title="STATEMENT OF CHARGES", no="Reference", date="Issued on", date_style=3,
               supplier_label="Vendor", cust="Purchaser", sub="Net", tax="Levy", total="Payable", cur="code"),
}


def render_pdf(inv: dict, template: str) -> bytes:
    t = TEMPLATES[template]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    cur = inv["currency"] if t["cur"] == "code" else inv["symbol"]
    pages = [inv["line_items"][i:i + 22] for i in range(0, len(inv["line_items"]), 22)] or [[]]
    for p_idx, chunk in enumerate(pages):
        y = H - 60
        if p_idx == 0:
            if t["supplier_label"]:
                c.setFont("Helvetica-Bold", 20)
                c.drawString(50, y, t["title"])
                c.setFont("Helvetica", 11)
                y -= 28
                c.drawString(50, y, f"{t['supplier_label']} {inv['supplier_name']}" if t["supplier_label"].endswith(":")
                             else f"{t['supplier_label']}: {inv['supplier_name']}")
            else:
                c.setFont("Helvetica-Bold", 16)
                c.drawString(50, y, inv["supplier_name"])
                c.setFont("Helvetica-Bold", 20)
                c.drawRightString(W - 50, y, t["title"])
                c.setFont("Helvetica", 9)
                y -= 16
                c.drawString(50, y, "12 Commerce Road, Business District")
            c.setFont("Helvetica", 11)
            y -= 24
            c.drawString(50, y, f"{t['no']} {inv['invoice_number']}")
            y -= 16
            c.drawString(50, y, f"{t['date']} {_date_str(inv['invoice_date'], t['date_style'])}")
            y -= 26
            if inv["customer_name"]:
                c.setFont("Helvetica-Bold", 11)
                c.drawString(50, y, t["cust"] if t["cust"].endswith(":") else t["cust"] + ":")
                c.setFont("Helvetica", 11)
                y -= 15
                c.drawString(50, y, inv["customer_name"])
                y -= 24
        if len(pages) > 1:
            c.setFont("Helvetica", 8)
            c.drawRightString(W - 50, 30, f"Page {p_idx + 1} of {len(pages)}  -  {t['no']} {inv['invoice_number']}"
                              if p_idx == 0 else f"Page {p_idx + 1} of {len(pages)}")
        c.setFont("Helvetica-Bold", 10)
        c.drawString(50, y, "Description")
        c.drawRightString(340, y, "Qty")
        c.drawRightString(440, y, "Unit Price")
        c.drawRightString(W - 50, y, "Amount")
        c.line(50, y - 4, W - 50, y - 4)
        c.setFont("Helvetica", 10)
        for it in chunk:
            y -= 17
            c.drawString(50, y, it["description"])
            c.drawRightString(340, y, str(it["quantity"]))
            c.drawRightString(440, y, money(it["unit_price"]))
            c.drawRightString(W - 50, y, money(it["amount"]))
        if p_idx == len(pages) - 1:
            y -= 30
            c.setFont("Helvetica", 11)
            rate = format(inv["tax_rate"].normalize(), "f")
            for label, val in ((t["sub"], inv["subtotal"]), (t["tax"].format(rate=rate), inv["tax"]),
                               (t["total"], inv["total"])):
                if label == t["total"]:
                    c.setFont("Helvetica-Bold", 12)
                c.drawString(330, y, label)
                c.drawRightString(W - 50, y, f"{cur} {money(val)}")
                y -= 18
            c.setFont("Helvetica", 8)
            c.drawString(50, 50, "Thank you for your business. Payment terms: 30 days.")
        c.showPage()
    c.save()
    return buf.getvalue()


def degrade(img: np.ndarray, rng: random.Random, level: str) -> np.ndarray:
    h, w = img.shape[:2]
    angle = rng.uniform(-2.5, 2.5) if level != "light" else rng.uniform(-0.8, 0.8)
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    img = cv2.warpAffine(img, m, (w, h), borderValue=(255, 255, 255))
    if level in ("medium", "heavy"):
        img = cv2.GaussianBlur(img, (3, 3), 0.8 if level == "medium" else 1.3)
    noise = np.random.default_rng(rng.randint(0, 10 ** 6)).normal(0, {"light": 4, "medium": 10, "heavy": 18}[level],
                                                                  img.shape)
    img = np.clip(img.astype(np.float32) * rng.uniform(0.85, 1.0) + noise + rng.uniform(-10, 15), 0, 255)
    img = img.astype(np.uint8)
    q = {"light": 85, "medium": 60, "heavy": 35}[level]
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def pdf_to_images(pdf_bytes: bytes, dpi: int) -> list[np.ndarray]:
    out = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)[:, :, ::-1].copy()
            out.append(arr)
    return out


def images_to_pdf(images: list[np.ndarray]) -> bytes:
    doc = pymupdf.open()
    for img in images:
        ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=enc.tobytes())
    data = doc.tobytes()
    doc.close()
    return data


# --------------------------------------------------------------------------- labels
def truth(inv: dict, pages: str | None = None) -> dict:
    return {
        "invoice_number": inv["invoice_number"], "invoice_date": inv["invoice_date"].isoformat(),
        "supplier_name": inv["supplier_name"], "customer_name": inv["customer_name"],
        "subtotal": str(inv["subtotal"]), "tax": str(inv["tax"]), "total": str(inv["total"]),
        "currency": inv["currency"],
        "line_items": [{k: str(v) for k, v in li.items()} for li in inv["line_items"]],
        "expected_issues": inv["expected_issues"], "pages": pages,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/dataset")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--digital", type=int, default=48, help="single digital PDFs (split over 4 layouts)")
    ap.add_argument("--scans", type=int, default=32, help="degraded scanned documents")
    ap.add_argument("--batch", type=int, default=20, help="invoices inside the multi-invoice batch PDF")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    if os.path.exists(args.out):
        shutil.rmtree(args.out)
    os.makedirs(args.out)
    labels: dict = {"seed": args.seed, "files": {}}
    idx = 0

    def new_inv(error=None):
        nonlocal idx
        idx += 1
        return make_invoice(rng, idx, error)

    def write(name, data, kind, invoices, template=None, expect_failure=False, extra=None):
        with open(os.path.join(args.out, name), "wb") as fh:
            fh.write(data)
        labels["files"][name] = {"kind": kind, "template": template, "expect_failure": expect_failure,
                                 "invoices": invoices, **(extra or {})}

    ledger_source = []
    # 1. digital PDFs, with ~10% injected arithmetic errors
    for i in range(args.digital):
        tpl = ["T1", "T2", "T3", "T4"][i % 4]
        err = "total_mismatch" if i % 12 == 5 else ("line_mismatch" if i % 12 == 9 else None)
        inv = new_inv(err)
        write(f"digital_{i:03d}_{tpl}.pdf", render_pdf(inv, tpl), "digital_pdf", [truth(inv)], tpl)
        if i < 16:
            ledger_source.append(inv)

    # 2. scanned documents in several formats and quality levels
    formats = ["pdf", "png", "jpg", "tiff"]
    for i in range(args.scans):
        tpl = ["T1", "T2", "T3", "T4"][i % 4]
        level = ["light", "medium", "heavy"][i % 3]
        fmt = formats[(i // 4) % 4]
        inv = new_inv()
        while len(inv["line_items"]) > 22:   # keep scanned images single-page
            inv = new_inv()
        img = degrade(pdf_to_images(render_pdf(inv, tpl), dpi=200 if level != "heavy" else 150)[0], rng, level)
        name = f"scan_{i:03d}_{tpl}_{level}.{fmt}"
        if fmt == "pdf":
            data = images_to_pdf([img])
        else:
            ext = ".tif" if fmt == "tiff" else f".{fmt}"
            ok, enc = cv2.imencode(ext, img, [cv2.IMWRITE_JPEG_QUALITY, 70] if fmt == "jpg" else [])
            data = enc.tobytes()
        write(name, data, f"scan_{fmt}", [truth(inv)], tpl, extra={"quality": level})

    # 3. multi-invoice batch PDF (segmentation test)
    batch_doc = pymupdf.open()
    batch_truth = []
    for i in range(args.batch):
        tpl = ["T1", "T2", "T3"][i % 3]
        inv = new_inv()
        part = pymupdf.open(stream=render_pdf(inv, tpl), filetype="pdf")
        start = batch_doc.page_count + 1
        batch_doc.insert_pdf(part)
        batch_truth.append(truth(inv, pages=f"{start}-{batch_doc.page_count}"))
        part.close()
    write("batch_multi_invoice.pdf", batch_doc.tobytes(), "batch_pdf", batch_truth, "mixed")
    batch_doc.close()

    # 4. spreadsheet ledgers mirroring 16 of the digital PDFs (2 deliberate disagreements)
    import openpyxl
    import xlwt

    rows, summary = [], []
    mismatch_numbers = {ledger_source[2]["invoice_number"], ledger_source[7]["invoice_number"]}
    for inv in ledger_source[:12]:
        total = inv["total"] + (Decimal("50.00") if inv["invoice_number"] in mismatch_numbers else 0)
        for li in inv["line_items"]:
            rows.append([inv["invoice_number"], inv["invoice_date"], inv["supplier_name"], inv["customer_name"] or "",
                         li["description"], int(li["quantity"]), float(li["unit_price"]), float(li["amount"]),
                         float(inv["subtotal"]), float(inv["tax"]), float(total), inv["currency"]])
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice Lines"
    ws.append(["Invoice No", "Invoice Date", "Supplier", "Customer", "Description", "Qty", "Unit Price", "Amount",
               "Subtotal", "Tax", "Total", "Currency"])
    for r in rows:
        ws.append(r)
    ws2 = wb.create_sheet("Notes")
    ws2.append(["Ledger exported from ERP"])
    ws2.append(["Contains invoice lines for reconciliation"])
    buf = io.BytesIO()
    wb.save(buf)
    ledger_truth = []
    for inv in ledger_source[:12]:
        t = truth(inv)
        if inv["invoice_number"] in mismatch_numbers:
            t["total"] = str(inv["total"] + Decimal("50.00"))
            t["expected_issues"] = ["TOTAL_MISMATCH", "CROSS_MISMATCH"]
        else:
            t["expected_issues"] = ["CROSS_VERIFIED"] + t["expected_issues"]
        ledger_truth.append(t)
    write("ledger_lines.xlsx", buf.getvalue(), "xlsx", ledger_truth)

    # CSV summary ledger (header-level only, different column names)
    csv_lines = ["Invoice Number,Invoice Date,Vendor,Client,Net Amount,VAT,Grand Total,Currency"]
    csv_truth = []
    for inv in ledger_source[12:16]:
        cust = inv["customer_name"] or ""
        csv_lines.append(f"{inv['invoice_number']},{inv['invoice_date'].strftime('%d/%m/%Y')},\"{inv['supplier_name']}\","
                         f"\"{cust}\",{inv['subtotal']},{inv['tax']},{inv['total']},{inv['currency']}")
        t = truth(inv)
        t["line_items"] = []
        csv_truth.append(t)
    write("ledger_summary.csv", ("\n".join(csv_lines) + "\n").encode(), "csv", csv_truth)

    # legacy XLS with a title row above the header (header detection)
    xb = xlwt.Workbook()
    xs = xb.add_sheet("Q1 Invoices")
    xs.write(0, 0, "Quarterly supplier invoices - exported")
    headers = ["Inv #", "Date", "Vendor Name", "Client Name", "Sub Total", "VAT Amount", "Total Amount", "Curr"]
    for c_i, h in enumerate(headers):
        xs.write(2, c_i, h)
    xls_truth = []
    for r_i in range(6):
        inv = new_inv()
        vals = [inv["invoice_number"], inv["invoice_date"].isoformat(), inv["supplier_name"], inv["customer_name"] or "",
                float(inv["subtotal"]), float(inv["tax"]), float(inv["total"]), inv["currency"]]
        for c_i, v in enumerate(vals):
            xs.write(3 + r_i, c_i, v)
        t = truth(inv)
        t["line_items"] = []
        xls_truth.append(t)
    xbuf = io.BytesIO()
    xb.save(xbuf)
    write("legacy_invoices.xls", xbuf.getvalue(), "xls", xls_truth)

    # 5. duplicate submission (same invoice, different file name)
    first = next(n for n in labels["files"] if n.startswith("digital_000"))
    with open(os.path.join(args.out, first), "rb") as fh:
        dup_bytes = fh.read()
    dup_truth = json.loads(json.dumps(labels["files"][first]["invoices"]))
    for t in dup_truth:
        t["expected_issues"] = ["DUPLICATE_INVOICE"]
    write("duplicate_of_digital_000.pdf", dup_bytes, "digital_pdf", dup_truth, "T1")

    # 6. corrupted / invalid files (expected failures)
    good_pdf = render_pdf(new_inv(), "T1")
    write("corrupted_truncated.pdf", good_pdf[:300], "corrupted", [], expect_failure=True)
    write("corrupted_image.png", b"\x89PNG\r\n\x1a\n" + os.urandom(2000), "corrupted", [], expect_failure=True)
    write("corrupted_sheet.xlsx", b"PK\x03\x04" + os.urandom(1500), "corrupted", [], expect_failure=True)

    with open(os.path.join(args.out, "labels.json"), "w") as fh:
        json.dump(labels, fh, indent=2, default=str)
    n_inv = sum(len(f["invoices"]) for f in labels["files"].values())
    print(f"wrote {len(labels['files'])} files / {n_inv} labelled invoices to {args.out}")


if __name__ == "__main__":
    main()
