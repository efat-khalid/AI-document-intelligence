"""File type detection from content (magic bytes), not just the extension."""
import zipfile
from io import BytesIO

ALLOWED_EXTENSIONS = {
    ".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".tif": "image", ".tiff": "image",
    ".xlsx": "xlsx", ".xls": "xls", ".csv": "csv",
}


class UnsupportedFileError(ValueError):
    pass


def sniff(data: bytes) -> tuple[str, str] | None:
    """Return (file_type, mime) detected from the first bytes, or None if unknown."""
    head = data[:16]
    if head.startswith(b"%PDF") or b"%PDF" in data[:1024]:
        return "pdf", "application/pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png"
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return "image", "image/tiff"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):  # OLE2 container (legacy .xls)
        return "xls", "application/vnd.ms-excel"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(data)) as z:
                names = z.namelist()
            if any(n.startswith("xl/") for n in names):
                if "xl/vbaProject.bin" in names:
                    raise UnsupportedFileError("Macro-enabled workbooks are not accepted")
                return "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        except zipfile.BadZipFile:
            return None
        return None
    return None


def _looks_like_text(data: bytes) -> bool:
    sample = data[:4096]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        try:
            sample.decode("latin-1")
            return True
        except UnicodeDecodeError:
            return False


def detect_file_type(filename: str, data: bytes) -> tuple[str, str]:
    """Validate an upload and return (file_type, mime).

    The extension must be allowed AND the content must match a known signature
    (CSV is accepted when the bytes are plain text).
    """
    if not data:
        raise UnsupportedFileError("File is empty")
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise UnsupportedFileError(f"Unsupported extension '{ext or '(none)'}'")
    expected = ALLOWED_EXTENSIONS[ext]
    if expected == "csv":
        if _looks_like_text(data):
            return "csv", "text/csv"
        raise UnsupportedFileError("CSV file is not valid text")
    detected = sniff(data)
    if detected is None:
        # Keep corrupted-but-plausible files so the pipeline can record a proper failure
        # (e.g. truncated PDF); reject anything that is clearly something else.
        if expected == "pdf" and b"%PDF" not in data[:1024]:
            raise UnsupportedFileError("Content is not a PDF")
        if expected in ("image", "xlsx", "xls"):
            raise UnsupportedFileError(f"Content does not match a {expected.upper()} file")
        return expected, "application/octet-stream"
    if detected[0] != expected and not (expected == "xls" and detected[0] == "xlsx"):
        raise UnsupportedFileError(f"Extension says {expected} but content is {detected[0]}")
    return detected
