"""Split a multi-page document (e.g. a 1,000-page PDF batch) into per-invoice page ranges."""
import re
from dataclasses import dataclass

INVOICE_NO_RE = re.compile(
    r"(?:invoice|inv|bill)\s*(?:no\.?|number|num|#|id)\s*[:.#]?\s*([A-Z0-9][A-Z0-9\-/_.]*\d[A-Z0-9\-/_]*)",
    re.IGNORECASE)
PAGE_X_OF_Y_RE = re.compile(r"page\s+(\d+)\s*(?:of|/)\s*(\d+)", re.IGNORECASE)
TITLE_RE = re.compile(r"^\s*(tax\s+)?invoice\b", re.IGNORECASE | re.MULTILINE)


@dataclass
class Segment:
    page_start: int
    page_end: int
    invoice_hint: str | None
    text: str

    @property
    def pages(self) -> str:
        return f"page {self.page_start}" if self.page_start == self.page_end else \
            f"pages {self.page_start}-{self.page_end}"


def find_invoice_number(text: str) -> str | None:
    m = INVOICE_NO_RE.search(text)
    return m.group(1).strip(".") if m else None


def _starts_new(text: str, current: Segment | None, inv_no: str | None) -> bool:
    if current is None:
        return True
    pm = PAGE_X_OF_Y_RE.search(text)
    if pm and int(pm.group(1)) > 1:
        return False                                  # explicit "Page 2 of 3" → continuation
    if inv_no and current.invoice_hint and inv_no.lower() != current.invoice_hint.lower():
        return True
    if inv_no and not current.invoice_hint:
        return True
    if pm and int(pm.group(1)) == 1:
        return True
    head = "\n".join(text.splitlines()[:8])
    if not inv_no and TITLE_RE.search(head) and re.search(r"\btotal\b", current.text, re.IGNORECASE):
        return True                                   # new invoice title after a finished invoice
    return False


def segment_pages(pages: list[tuple[int, str]]) -> list[Segment]:
    """pages: [(page_number, text)] in order. Empty pages are attached to the current segment."""
    segments: list[Segment] = []
    current: Segment | None = None
    for number, text in pages:
        if not text.strip():
            if current:
                current.page_end = number
            continue
        inv_no = find_invoice_number(text)
        if _starts_new(text, current, inv_no):
            current = Segment(number, number, inv_no, text)
            segments.append(current)
        else:
            current.page_end = number
            current.text += f"\n\n--- page {number} ---\n{text}"
            current.invoice_hint = current.invoice_hint or inv_no
    return segments
