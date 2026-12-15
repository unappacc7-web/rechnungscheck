"""Read-only ingestion. Originals are never modified (GoBD)."""
from __future__ import annotations

import hashlib
import io
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .ocr import ocr_image_file, ocr_pdf_file

logging.getLogger("pypdf").setLevel(logging.ERROR)

XML_NAME_HINTS = ("factur-x", "zugferd", "xrechnung", "ubl", "cii", "invoice")


def safe_name(path: Path) -> str:
    """File name that is always valid UTF-8 (bytes that are not become \\xNN), so it can be stored, printed and exported."""
    return Path(path).name.encode("utf-8", errors="backslashreplace").decode("utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class RawDocument:
    path: Path
    sha256: str
    kind: str                           # xml | pdf | json | image | unsupported
    xml_bytes: Optional[bytes] = None   # standalone XML or XML embedded in PDF
    text: str = ""                      # PDF text layer or OCR text (may be empty for scans)
    layout_text: str = ""               # spatially laid-out PDF text (loaded lazily when needed)
    ocr_used: bool = False              # True if `text` came from local OCR rather than native PDF text
    problems: list[str] = field(default_factory=list)
    _layout_loader: Optional[Callable[[], str]] = field(default=None, repr=False, compare=False)

    def get_layout_text(self) -> str:
        """Return spatially laid-out PDF text, computing it lazily on first demand."""
        if not self.layout_text and self._layout_loader is not None:
            self.layout_text = self._layout_loader()
            self._layout_loader = None
        return self.layout_text


def _embedded_xml(reader) -> Optional[bytes]:
    try:
        attachments = reader.attachments
    except Exception:
        return None
    candidates = []
    for name, blobs in attachments.items():
        if name.lower().endswith(".xml"):
            for b in blobs:
                candidates.append((name, b))
    if not candidates:
        return None
    for name, blob in candidates:
        if any(h in name.lower() for h in XML_NAME_HINTS):
            return blob
    return candidates[0][1]


def _extract_layout_from_bytes(pdf_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text(extraction_mode="layout") or "")
            except Exception:
                pages.append("")
        return "\n".join(pages).strip()
    except Exception:
        return ""


def load_document(path: Path, use_ocr: bool = False,
                  ocr_engine: Optional[Callable[[Path], str]] = None,
                  precomputed_sha: Optional[str] = None) -> RawDocument:
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix == ".xml":
        data = path.read_bytes()
        sha = precomputed_sha or hashlib.sha256(data).hexdigest()
        return RawDocument(path, sha, "xml", xml_bytes=data)
    if suffix == ".json":
        sha = precomputed_sha or sha256_file(path)
        return RawDocument(path, sha, "json")
    if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
        sha = precomputed_sha or sha256_file(path)
        doc = RawDocument(path, sha, "image")
        if use_ocr:
            ocr_text, err = ocr_image_file(path, engine=ocr_engine)
            if ocr_text:
                doc.text = ocr_text
                doc.ocr_used = True
            else:
                doc.problems.append(err or "Image scan: OCR yielded no readable text")
        else:
            doc.problems.append("Image scan: enable OCR (--ocr) or review manually")
        return doc
    if suffix != ".pdf":
        sha = precomputed_sha or sha256_file(path)
        return RawDocument(path, sha, "unsupported")

    pdf_bytes = path.read_bytes()
    sha = precomputed_sha or hashlib.sha256(pdf_bytes).hexdigest()
    doc = RawDocument(path, sha, "pdf")
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        doc.xml_bytes = _embedded_xml(reader)
        pages = [page.extract_text() or "" for page in reader.pages]
        doc.text = "\n".join(pages).strip()
        if not doc.xml_bytes and doc.text:
            doc._layout_loader = lambda b=pdf_bytes: _extract_layout_from_bytes(b)
        if use_ocr and not doc.xml_bytes and not doc.text:
            ocr_text, err = ocr_pdf_file(path, engine=ocr_engine)
            if ocr_text:
                doc.text = ocr_text
                doc.ocr_used = True
            elif err:
                doc.problems.append(err)
    except Exception as exc:
        doc.problems.append(f"PDF unreadable: {exc}")
    return doc
