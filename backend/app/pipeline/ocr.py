"""OCR with image pre-processing for poor-quality scans."""
from dataclasses import dataclass

import cv2
import numpy as np
import pytesseract

from app.config import get_settings


@dataclass
class OcrResult:
    text: str
    confidence: float  # mean word confidence 0..100 (-1 if nothing recognised)


def _deskew(gray: np.ndarray) -> np.ndarray:
    inv = cv2.bitwise_not(gray)
    thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) < 50:
        return gray
    angle = cv2.minAreaRect(coords.astype(np.float32))[-1]
    # minAreaRect returns angles in [0, 90); map to a small correction around 0
    if angle > 45:
        angle -= 90
    if abs(angle) < 0.3 or abs(angle) > 15:
        return gray
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w // 2, h // 2), angle, 1.0)
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def preprocess(img: np.ndarray) -> np.ndarray:
    """Grayscale → upscale small images → denoise → deskew → adaptive binarisation."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape
    if max(h, w) < 1600:  # low resolution: upscale so glyphs are ~30px tall
        scale = 1600 / max(h, w)
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    gray = cv2.fastNlMeansDenoising(gray, None, h=10, templateWindowSize=7, searchWindowSize=21)
    gray = _deskew(gray)
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)


def _run_tesseract(img: np.ndarray, lang: str) -> OcrResult:
    data = pytesseract.image_to_data(img, lang=lang, config="--oem 1 --psm 6",
                                     output_type=pytesseract.Output.DICT)
    confs = [float(c) for c, t in zip(data["conf"], data["text"]) if t.strip() and float(c) >= 0]
    # rebuild text with line structure
    lines: dict[tuple, list[str]] = {}
    for i, word in enumerate(data["text"]):
        if word.strip():
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            lines.setdefault(key, []).append(word)
    text = "\n".join(" ".join(ws) for _, ws in sorted(lines.items()))
    return OcrResult(text=text, confidence=(sum(confs) / len(confs)) if confs else -1.0)


def ocr_image(img: np.ndarray, lang: str | None = None) -> OcrResult:
    """OCR an image. Tries the pre-processed version first and falls back to the raw
    grayscale image if that gives a better confidence (binarisation can hurt clean scans)."""
    lang = lang or get_settings().ocr_lang
    processed = _run_tesseract(preprocess(img), lang)
    if processed.confidence >= 85:
        return processed
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    raw = _run_tesseract(gray, lang)
    return raw if raw.confidence > processed.confidence else processed


def ocr_image_bytes(data: bytes) -> list[OcrResult]:
    """OCR an image file; multi-frame TIFFs produce one result per frame."""
    from PIL import Image, ImageSequence
    import io

    results: list[OcrResult] = []
    with Image.open(io.BytesIO(data)) as im:
        for frame in ImageSequence.Iterator(im):
            arr = np.array(frame.convert("RGB"))[:, :, ::-1].copy()
            results.append(ocr_image(arr))
    return results
