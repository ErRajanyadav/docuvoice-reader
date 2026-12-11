"""
ocr_engine.py
-------------
Handles turning a user-selected file (image or PDF) into plain text.

- Images -> run through the DSP preprocessing pipeline, then Tesseract OCR.
- Text-based PDFs -> extract embedded text directly (fast, perfect accuracy,
  no OCR needed at all).
- Scanned/image-only PDFs -> render each page to an image (via pdf2image /
  poppler), run the same DSP preprocessing + OCR as a normal image.
"""

import os

from PIL import Image

from .config import SUPPORTED_IMAGE_EXTS, SUPPORTED_PDF_EXTS
from .image_processing import preprocess_for_ocr

try:
    import pytesseract
    _HAVE_TESSERACT = True
except ImportError:  # pragma: no cover
    _HAVE_TESSERACT = False

try:
    import pdfplumber
    _HAVE_PDFPLUMBER = True
except ImportError:  # pragma: no cover
    _HAVE_PDFPLUMBER = False

try:
    from pdf2image import convert_from_path
    _HAVE_PDF2IMAGE = True
except ImportError:  # pragma: no cover
    _HAVE_PDF2IMAGE = False


class OCRError(Exception):
    pass


def _get_ocr_lang_string() -> str:
    """
    Builds the Tesseract '+'-joined language string based on what language
    data is actually installed, so this never crashes on a system that only
    has English installed — it just quietly OCRs English-only in that case.
    """
    try:
        available = set(pytesseract.get_languages(config=""))
    except Exception:
        return "eng"
    langs = [l for l in ("eng", "hin") if l in available]
    return "+".join(langs) if langs else "eng"


def _ocr_image(image: Image.Image) -> str:
    if not _HAVE_TESSERACT:
        raise OCRError(
            "pytesseract is not installed, or the Tesseract OCR binary "
            "isn't on your system PATH. See the README's installation steps."
        )
    processed = preprocess_for_ocr(image)
    lang = _get_ocr_lang_string()
    try:
        text = pytesseract.image_to_string(processed, lang=lang)
    except pytesseract.TesseractNotFoundError:
        raise OCRError(
            "Tesseract OCR engine not found. Install it separately from "
            "pytesseract (see README) — pytesseract is just a Python wrapper."
        )
    return text.strip()


def _extract_pdf_text_layer(path: str):
    """Try pulling embedded text directly. Returns None if the PDF looks
    like a scanned/image-only document (no meaningful text layer)."""
    if not _HAVE_PDFPLUMBER:
        return None
    try:
        with pdfplumber.open(path) as pdf:
            pages_text = [page.extract_text() or "" for page in pdf.pages]
    except Exception:
        return None

    combined = "\n\n".join(t.strip() for t in pages_text).strip()
    # Heuristic: if there's barely any extractable text, treat as scanned.
    if len(combined) < 20:
        return None
    return combined


def _ocr_pdf_pages(path: str) -> str:
    if not _HAVE_PDF2IMAGE:
        raise OCRError(
            "This PDF appears to be scanned (no embedded text) and "
            "pdf2image/poppler isn't available to render it as images. "
            "Install poppler (see README) or provide a text-based PDF."
        )
    try:
        pages = convert_from_path(path)
    except Exception as exc:
        raise OCRError(f"Could not render PDF pages: {exc}")

    texts = []
    for i, page_image in enumerate(pages, start=1):
        page_text = _ocr_image(page_image)
        texts.append(f"--- Page {i} ---\n{page_text}")
    return "\n\n".join(texts)


def extract_text(path: str) -> str:
    """Main entry point used by the GUI. Returns extracted plain text."""
    if not os.path.exists(path):
        raise OCRError(f"File not found: {path}")

    ext = os.path.splitext(path)[1].lower()

    if ext in SUPPORTED_IMAGE_EXTS:
        image = Image.open(path)
        return _ocr_image(image)

    if ext in SUPPORTED_PDF_EXTS:
        text_layer = _extract_pdf_text_layer(path)
        if text_layer is not None:
            return text_layer
        return _ocr_pdf_pages(path)

    raise OCRError(
        f"Unsupported file type '{ext}'. Supported: "
        f"{', '.join(SUPPORTED_IMAGE_EXTS + SUPPORTED_PDF_EXTS)}"
    )
