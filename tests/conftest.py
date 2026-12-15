import io
from pathlib import Path

import pytest

from docpipe.review_queue import ReviewStore


@pytest.fixture
def store():
    return ReviewStore(":memory:")


@pytest.fixture
def inbox(tmp_path) -> Path:
    d = tmp_path / "inbox"
    d.mkdir()
    return d


def make_text_pdf(path: Path, lines: list[str]) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 800
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 18
    c.save()
    return path


def make_pdf_with_xml(path: Path, xml: str, name="factur-x.xml") -> Path:
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    w.add_attachment(name, xml.encode("utf-8"))
    buf = io.BytesIO()
    w.write(buf)
    path.write_bytes(buf.getvalue())
    return path


def make_hybrid_pdf(path: Path, xml: str, visible_lines: list[str]) -> Path:
    """ZUGFeRD-style PDF: a visible text page PLUS the embedded XML."""
    from pypdf import PdfWriter
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for ln in visible_lines:
        c.drawString(50, y, ln)
        y -= 18
    c.save()
    w = PdfWriter(clone_from=io.BytesIO(buf.getvalue()))
    w.add_attachment("factur-x.xml", xml.encode("utf-8"))
    out = io.BytesIO()
    w.write(out)
    path.write_bytes(out.getvalue())
    return path
