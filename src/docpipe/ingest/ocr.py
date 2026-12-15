"""Optional local OCR for scanned PDFs and invoice images (Tesseract, 100% offline).

Install optional dependencies to enable:
    pip install -e ".[ocr]"
plus the Tesseract binary with German language data (`deu`).
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable, Optional


def ocr_available() -> bool:
    """True when pytesseract, Pillow and the tesseract binary are all available locally."""
    try:
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    cmd = getattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract")
    return bool(shutil.which(cmd) or Path(cmd).is_file())


def _run_tesseract(img, lang: str = "deu+eng") -> str:
    import pytesseract
    try:
        return pytesseract.image_to_string(img, lang=lang) or ""
    except pytesseract.TesseractError:
        # German traineddata may not be installed: fall back to default English.
        return pytesseract.image_to_string(img) or ""


def ocr_image_file(path: Path, lang: str = "deu+eng",
                   engine: Optional[Callable[[Path], str]] = None) -> tuple[str, Optional[str]]:
    """Run local OCR on an image file. Returns (text, error_message)."""
    if engine is not None:
        try:
            return (engine(path) or "").strip(), None
        except Exception as exc:
            return "", f"OCR failed: {exc}"
    if not ocr_available():
        return "", 'OCR requested, but pytesseract/Tesseract is not installed (install Tesseract with "deu" and pip install -e ".[ocr]")'
    try:
        from PIL import Image
        with Image.open(path) as img:
            return _run_tesseract(img, lang=lang).strip(), None
    except Exception as exc:
        return "", f"Image OCR failed: {exc}"


def ocr_pdf_file(path: Path, lang: str = "deu+eng", max_pages: int = 10,
                 engine: Optional[Callable[[Path], str]] = None) -> tuple[str, Optional[str]]:
    """Render each PDF page locally and run OCR. Returns (text, error_message)."""
    if engine is not None:
        try:
            return (engine(path) or "").strip(), None
        except Exception as exc:
            return "", f"OCR failed: {exc}"
    if not ocr_available():
        return "", 'OCR requested, but pytesseract/Tesseract is not installed (install Tesseract with "deu" and pip install -e ".[ocr]")'
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return "", 'PDF OCR requires pypdfium2 (pip install -e ".[ocr]")'
    try:
        pdf = pdfium.PdfDocument(str(path))
        pages_text: list[str] = []
        n_pages = min(len(pdf), max_pages)
        for i in range(n_pages):
            page = pdf[i]
            bitmap = page.render(scale=2.0)
            pil_img = bitmap.to_pil()
            pages_text.append(_run_tesseract(pil_img, lang=lang))
            page.close()
        pdf.close()
        return "\n".join(pages_text).strip(), None
    except Exception as exc:
        return "", f"PDF OCR failed: {exc}"
