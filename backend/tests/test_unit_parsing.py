"""Unit tests: file detection, normalisation, PDF/OCR/spreadsheet parsing, segmentation."""
import io
from datetime import date
from decimal import Decimal

import pymupdf
import pytest

from app.extraction.normalize import normalize_currency, parse_amount, parse_date
from app.pipeline import pdf as pdf_mod
from app.pipeline.detect import UnsupportedFileError, detect_file_type
from app.pipeline.ocr import ocr_image_bytes
from app.pipeline.segment import segment_pages
from app.pipeline.spreadsheet import map_header, parse_spreadsheet
from eval import generate_dataset as gen


# ---------------------------------------------------------------- detection
class TestDetect:
    def test_pdf(self, sample_pdf):
        assert detect_file_type("a.pdf", sample_pdf)[0] == "pdf"

    def test_png(self, scanned_png):
        assert detect_file_type("scan.PNG", scanned_png) == ("image", "image/png")

    def test_extension_content_mismatch_rejected(self, sample_pdf):
        with pytest.raises(UnsupportedFileError):
            detect_file_type("fake.png", sample_pdf)

    def test_unsupported_extension(self):
        with pytest.raises(UnsupportedFileError):
            detect_file_type("run.exe", b"MZ....")

    def test_empty_file(self):
        with pytest.raises(UnsupportedFileError):
            detect_file_type("x.csv", b"")

    def test_csv_text(self):
        assert detect_file_type("x.csv", b"a,b\n1,2\n")[0] == "csv"

    def test_binary_csv_rejected(self):
        with pytest.raises(UnsupportedFileError):
            detect_file_type("x.csv", b"\x00\x01\x02binary")

    def test_macro_workbook_rejected(self):
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", "<x/>")
            z.writestr("xl/vbaProject.bin", "macro")
        with pytest.raises(UnsupportedFileError, match="Macro"):
            detect_file_type("m.xlsx", buf.getvalue())


# ---------------------------------------------------------------- normalisation
@pytest.mark.parametrize("raw,expected", [
    ("1,234.50", "1234.50"), ("1.234,50", "1234.50"), ("$ 99", "99"), ("(12.00)", "-12.00"),
    ("BDT 64,314.75", "64314.75"), ("12,50", "12.50"), (1500.255, "1500.255"), ("abc", None), ("", None),
])
def test_parse_amount(raw, expected):
    got = parse_amount(raw)
    assert (got is None and expected is None) or got == Decimal(expected)


@pytest.mark.parametrize("raw,expected", [
    ("17/06/2024", date(2024, 6, 17)), ("Aug 24, 2024", date(2024, 8, 24)), ("2025-03-05", date(2025, 3, 5)),
    ("31 August 2025", date(2025, 8, 31)), ("5th March 2025", date(2025, 3, 5)), ("not a date", None),
    ("31/02/2024", None),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw,expected", [("$", "USD"), ("eur", "EUR"), ("Tk", "BDT"), ("€ 5", "EUR"), ("XYZ", None)])
def test_currency(raw, expected):
    assert normalize_currency(raw) == expected


# ---------------------------------------------------------------- PDF
class TestPdf:
    def test_digital_text_layer(self, tmp_path, sample_pdf, sample_invoice):
        p = tmp_path / "d.pdf"
        p.write_bytes(sample_pdf)
        pages = pdf_mod.extract_pages(str(p))
        assert pages[0].method == "text"
        assert sample_invoice["invoice_number"] in pages[0].text

    def test_scanned_pdf_uses_ocr(self, tmp_path, sample_invoice, rng):
        img = gen.degrade(gen.pdf_to_images(gen.render_pdf(sample_invoice, "T1"), dpi=200)[0], rng, "light")
        p = tmp_path / "s.pdf"
        p.write_bytes(gen.images_to_pdf([img]))
        pages = pdf_mod.extract_pages(str(p))
        assert pages[0].method == "ocr"
        assert pages[0].ocr_confidence and pages[0].ocr_confidence > 50
        assert sample_invoice["supplier_name"].split()[0] in pages[0].text

    def test_multi_page_range(self, tmp_path):
        doc = pymupdf.open()
        for i in range(5):
            doc.new_page().insert_text((72, 72), f"Page body number {i + 1} with enough text to count as digital")
        p = tmp_path / "m.pdf"
        doc.save(str(p))
        assert pdf_mod.page_count(str(p)) == 5
        pages = pdf_mod.extract_pages(str(p), 2, 4)
        assert [x.page_number for x in pages] == [2, 3, 4]

    def test_corrupted_pdf_raises(self, tmp_path, sample_pdf):
        p = tmp_path / "bad.pdf"
        p.write_bytes(sample_pdf[:200])
        with pytest.raises(pdf_mod.CorruptedFileError):
            pdf_mod.page_count(str(p))

    def test_password_protected_pdf(self, tmp_path, sample_pdf):
        doc = pymupdf.open(stream=sample_pdf, filetype="pdf")
        p = tmp_path / "locked.pdf"
        doc.save(str(p), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
        with pytest.raises(pdf_mod.CorruptedFileError, match="password"):
            pdf_mod.page_count(str(p))


# ---------------------------------------------------------------- OCR
class TestOcr:
    def test_degraded_png(self, scanned_png, sample_invoice):
        res = ocr_image_bytes(scanned_png)
        assert len(res) == 1
        assert res[0].confidence > 40
        assert "Description" in res[0].text or "Qty" in res[0].text

    def test_multiframe_tiff(self, sample_invoice, rng):
        from PIL import Image

        imgs = gen.pdf_to_images(gen.render_pdf(sample_invoice, "T2"), dpi=150)
        frames = [Image.fromarray(i[:, :, ::-1]) for i in imgs * 2]
        buf = io.BytesIO()
        frames[0].save(buf, format="TIFF", save_all=True, append_images=frames[1:])
        assert len(ocr_image_bytes(buf.getvalue())) == len(frames)


# ---------------------------------------------------------------- spreadsheets
class TestSpreadsheet:
    def test_header_synonyms(self):
        assert map_header("Inv #")[0] == "invoice_number"
        assert map_header("Grand Total")[0] == "total"
        assert map_header("VAT Amount")[0] == "tax"
        assert map_header("Unnamed: 3")[0] is None

    def test_xlsx_multi_sheet_line_items(self, tmp_path):
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Invoice No", "Date", "Supplier", "Description", "Qty", "Unit Price", "Amount", "Total"])
        ws.append(["INV-1", "2025-01-05", "Apex Ltd", "Paper", 2, 10.0, 20.0, 50.0])
        ws.append(["INV-1", "2025-01-05", "Apex Ltd", "Toner", 1, 30.0, 30.0, 50.0])
        ws.append(["INV-2", "2025-01-06", "Bluewave", "Freight", 1, 99.5, 99.5, 99.5])
        wb.create_sheet("Empty")
        notes = wb.create_sheet("Notes")
        notes.append(["free text only"])
        p = tmp_path / "l.xlsx"
        wb.save(str(p))
        sheets = parse_spreadsheet(str(p), "xlsx")
        assert len(sheets) == 3
        invs = sheets[0].invoices
        assert [i.invoice_number for i in invs] == ["INV-1", "INV-2"]
        assert len(invs[0].line_items) == 2 and invs[0].total == Decimal("50.0")
        assert invs[0].invoice_date == date(2025, 1, 5)
        assert sheets[1].error == "empty sheet"
        assert sheets[2].invoices == []

    def test_csv_semicolon_and_encoding(self, tmp_path):
        p = tmp_path / "x.csv"
        p.write_bytes("Invoice Number;Vendor;Grand Total;Currency\nA-1;Café Ltd;1.234,50;EUR\n".encode("cp1252"))
        inv = parse_spreadsheet(str(p), "csv")[0].invoices[0]
        assert inv.supplier_name == "Café Ltd" and inv.total == Decimal("1234.50") and inv.currency == "EUR"

    def test_xls_with_title_row(self, tmp_path):
        import xlwt

        wb = xlwt.Workbook()
        ws = wb.add_sheet("S")
        ws.write(0, 0, "Report title")
        for c, h in enumerate(["Inv #", "Vendor Name", "Total Amount"]):
            ws.write(2, c, h)
        ws.write(3, 0, "X-9")
        ws.write(3, 1, "Delta")
        ws.write(3, 2, 10.5)
        p = tmp_path / "x.xls"
        wb.save(str(p))
        inv = parse_spreadsheet(str(p), "xls")[0].invoices[0]
        assert (inv.invoice_number, inv.supplier_name, inv.total) == ("X-9", "Delta", Decimal("10.5"))

    def test_corrupted_xlsx(self, tmp_path):
        p = tmp_path / "bad.xlsx"
        p.write_bytes(b"PK\x03\x04garbage")
        with pytest.raises(pdf_mod.CorruptedFileError):
            parse_spreadsheet(str(p), "xlsx")


# ---------------------------------------------------------------- segmentation
def test_segment_multi_invoice():
    pages = [
        (1, "ACME\nInvoice No: A-1\nPage 1 of 2\nitems"),
        (2, "Page 2 of 2\nmore items\nTotal 50.00"),
        (3, "BETA\nInvoice No: B-7\nTotal 20.00"),
        (4, ""),
        (5, "INVOICE\nGamma Ltd\nTotal 9.00"),
    ]
    segs = segment_pages(pages)
    assert [(s.page_start, s.page_end, s.invoice_hint) for s in segs] == \
        [(1, 2, "A-1"), (3, 4, "B-7"), (5, 5, None)]
