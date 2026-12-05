"""Parsing helpers for amounts, dates, currencies. Never guess: return None when unsure."""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "৳": "BDT", "₨": "PKR"}
ISO_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "INR", "BDT", "PKR", "CAD", "AUD", "CHF", "CNY", "SGD",
                  "AED", "SAR", "MYR", "NZD", "SEK", "NOK", "DKK", "ZAR", "HKD", "THB", "IDR", "PHP"}
CURRENCY_WORDS = {"TK": "BDT", "TAKA": "BDT", "RS": "INR", "DOLLAR": "USD", "DOLLARS": "USD", "EURO": "EUR",
                  "EUROS": "EUR", "POUND": "GBP", "POUNDS": "GBP"}


def parse_amount(value) -> Decimal | None:
    """'1,234.50' → 1234.50 ; '1.234,50' → 1234.50 ; '(12.00)' → -12.00 ; '$ 99' → 99."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        if value != value:  # NaN
            return None
        return Decimal(str(round(value, 4)))
    s = str(value).strip()
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^\d.,]", "", s)
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):     # European: 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:                                # US: 1,234.56
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 2 and len(parts) == 2:   # 12,50 decimal comma
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if negative else d


_DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%m-%d-%Y", "%d.%m.%Y",
                 "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y", "%d-%b-%Y",
                 "%d %b, %Y", "%Y%m%d"]


def parse_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if hasattr(value, "to_pydatetime"):  # pandas Timestamp
        try:
            return value.to_pydatetime().date()
        except (ValueError, TypeError):
            return None
    s = re.sub(r"\s+", " ", str(value).strip().rstrip(".")).replace("Sept", "Sep")
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s)
    if not s:
        return None
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.strptime(s, fmt).date()
            if 1990 <= d.year <= 2100:
                return d
        except ValueError:
            continue
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ]", s)
    if m:
        return parse_date(m.group(1))
    return None


def normalize_currency(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if s in CURRENCY_SYMBOLS:
        return CURRENCY_SYMBOLS[s]
    up = re.sub(r"[^A-Za-z]", "", s).upper()
    if up in ISO_CURRENCIES:
        return up
    if up in CURRENCY_WORDS:
        return CURRENCY_WORDS[up]
    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in s:
            return code
    return None


def clean_text(value) -> str | None:
    if value is None:
        return None
    s = re.sub(r"\s+", " ", str(value)).strip(" :,-\t")
    return s or None


def normalize_invoice_number(value) -> str | None:
    s = clean_text(value)
    if not s:
        return None
    if isinstance(value, float) and value.is_integer():
        s = str(int(value))
    return s.lstrip("#").strip() or None


def norm_key(s: str | None) -> str:
    """Normalisation used for matching/deduplication (case, punctuation, legal suffixes)."""
    if not s:
        return ""
    s = s.lower()
    s = re.sub(r"\b(inc|ltd|llc|limited|corp|corporation|co|plc|gmbh|pvt|private)\b\.?", "", s)
    return re.sub(r"[^a-z0-9]", "", s)
