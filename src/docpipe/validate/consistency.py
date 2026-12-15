"""Hybrid PDFs (ZUGFeRD / Factur-X) carry two layers: the visible page and the embedded XML."""
from __future__ import annotations

import re
from decimal import Decimal

from ..models import Invoice, Issue, Reason, Severity


def amount_forms(x: Decimal) -> set[str]:
    """All common ways an amount is printed: 1.990,15 | 1 990,15 | 1990,15 | 1,990.15 | 1990.15 | 1.990,-"""
    ip, fp = f"{abs(x):.2f}".split(".")
    grouped = f"{int(ip):,}"
    de_grouped = grouped.replace(",", ".")
    sp_grouped = grouped.replace(",", " ")
    forms = {
        f"{ip},{fp}", f"{ip}.{fp}",
        f"{de_grouped},{fp}", f"{sp_grouped},{fp}", f"{grouped}.{fp}",
    }
    if fp == "00":
        forms.update({f"{ip},-", f"{de_grouped},-", f"{ip},\u2013", f"{de_grouped},\u2013"})
    return forms


def _norm(text: str) -> str:
    return re.sub(r"[\s\u00a0\u202f]+", " ", text).lower()


def check_visible_matches_xml(inv: Invoice, visible_text: str) -> list[Issue]:
    if not visible_text or len(visible_text.strip()) < 20:
        return []
    text = _norm(visible_text)
    missing = []
    if inv.total_gross is not None and not any(f in text for f in amount_forms(inv.total_gross)):
        missing.append(f"gross total {inv.total_gross}")
    if inv.invoice_number and _norm(inv.invoice_number) not in text:
        missing.append(f"invoice number {inv.invoice_number}")
    if not missing:
        return []
    return [Issue(code=Reason.PDF_XML_MISMATCH, severity=Severity.WARNING,
                  message="Visible PDF page does not show the embedded XML's " + " and ".join(missing)
                          + ": a human and a machine would read different data")]
