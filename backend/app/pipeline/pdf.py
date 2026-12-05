"""PDF text extraction: digital text layer per page, OCR fallback per page."""
import io
import logging
from dataclasses import dataclass

import numpy as np
import pymupdf

from app.config import get_settings
from app.pipeline.ocr import ocr_image

log = logging.getLogger(__name__)


class CorruptedFileError(Exception):
    pass


@dataclass
class PageResult:
    page_number: int
    method: str              # text | ocr | failed
    text: str
    ocr_confidence: float | None = None
    error: str | None = None
    label: str = ""


def _repair_with_pikepdf(path: str) -> bytes:
    import pikepdf

    out = io.BytesIO()
    with pikepdf.open(path) as pdf:
        pdf.save(out)
    return out.getvalue()


def open_pdf(path: str) -> pymupdf.Document:
    """Open a PDF, attempting a structural repair if it is damaged."""
    try:
        doc = pymupdf.open(path, filetype="pdf")
        if doc.page_count == 0:
            raise ValueError("PDF has no pages")
    except Exception as first:  # noqa: BLE001
        log.warning("PDF open failed (%s), trying repair", first)
        try:
            doc = pymupdf.open(stream=_repair_with_pikepdf(path), filetype="pdf")
            if doc.page_count == 0:
                raise ValueError("PDF has no pages")
        except Exception as second:  # noqa: BLE001
            raise CorruptedFileError(f"Unreadable PDF: {first}; repair failed: {second}") from second
    if doc.needs_pass:
        raise CorruptedFileError("PDF is password-protected")
    return doc


def page_count(path: str) -> int:
    with open_pdf(path) as doc:
        return doc.page_count


def _page_to_bgr(page: pymupdf.Page, dpi: int) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return arr[:, :, ::-1].copy()


def extract_page(page: pymupdf.Page) -> PageResult:
    s = get_settings()
    number = page.number + 1
    try:
        text = page.get_text("text", sort=True).strip()
        if len(text) >= s.min_text_chars_per_page:
            return PageResult(number, "text", text)
        # Scanned page (or nearly empty text layer): OCR the rendered image
        result = ocr_image(_page_to_bgr(page, s.ocr_dpi))
        ocr_text = result.text.strip()
        if len(ocr_text) < len(text):  # OCR found less than the text layer
            return PageResult(number, "text", text)
        return PageResult(number, "ocr", ocr_text, ocr_confidence=round(result.confidence, 1))
    except Exception as exc:  # noqa: BLE001 - one bad page must not kill the document
        log.exception("page %s failed", number)
        return PageResult(number, "failed", "", error=str(exc)[:500])


def extract_pages(path: str, start: int = 1, end: int | None = None) -> list[PageResult]:
    """Extract pages [start, end] (1-based, inclusive)."""
    with open_pdf(path) as doc:
        end = min(end or doc.page_count, doc.page_count)
        return [extract_page(doc[i - 1]) for i in range(start, end + 1)]
