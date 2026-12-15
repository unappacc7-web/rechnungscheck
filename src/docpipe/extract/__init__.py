"""Extraction order (cheapest and most trustworthy first):
1. embedded / standalone structured XML (CII, UBL, ZUGFeRD 1.x)  -> confidence 1.0
2. JSON fixtures / pre-structured data
3. PDF text layer / optional local OCR + regex                   -> confidence from fields found
4. local LLM (opt-in)                                            -> always routed to review
"""
from __future__ import annotations

import json
from typing import Optional

from defusedxml import ElementTree as SafeET

from ..ingest import RawDocument
from ..models import DeliveryNote, Extraction, Invoice
from .cii import parse_cii
from .llm import extract_with_llm
from .textparse import is_delivery_note, looks_like_invoice, parse_delivery_text, parse_invoice_text
from .ubl import parse_ubl
from .xmlutil import find, local
from .zugferd1 import parse_zugferd1


class UnsupportedFormat(ValueError):
    """Well-formed XML we do not understand (FatturaPA, empty ZUGFeRD 1.x shell, ...). Not the same as corrupt."""


UNSUPPORTED_ROOTS = {
    "FatturaElettronica": "Italian FatturaPA XML",
}


def extract_xml(xml_bytes: bytes) -> Extraction:
    root = SafeET.fromstring(xml_bytes)
    tag = local(root.tag)
    if tag == "CrossIndustryInvoice":
        return Extraction(invoice=parse_cii(root), method="cii_xml", confidence=1.0)
    if tag == "CrossIndustryDocument":
        if find(root, "HeaderExchangedDocument") is None and find(root, "SpecifiedSupplyChainTradeTransaction") is None:
            raise UnsupportedFormat("ZUGFeRD 1.x (empty or incomplete XML)")
        return Extraction(invoice=parse_zugferd1(root), method="zugferd1_xml", confidence=1.0)
    if tag == "Invoice":
        return Extraction(invoice=parse_ubl(root), method="ubl_xml", confidence=1.0)
    if tag == "CreditNote":
        return Extraction(invoice=parse_ubl(root, credit_note=True), method="ubl_xml", confidence=1.0)
    if tag in UNSUPPORTED_ROOTS:
        raise UnsupportedFormat(UNSUPPORTED_ROOTS[tag])
    raise UnsupportedFormat(f"XML document of type <{tag}>, not a known invoice format")


def extract_json(raw: RawDocument) -> Extraction:
    data = json.loads(raw.path.read_text(encoding="utf-8"))
    kind = data.pop("doc_type", "invoice")
    if kind == "delivery_note":
        return Extraction(delivery_note=DeliveryNote.model_validate(data), method="json")
    return Extraction(invoice=Invoice.model_validate(data), method="json")


def _plain_reading_is_complete(ex: Extraction) -> bool:
    if ex.invoice is None:
        return False
    if any("no consistent" in n for n in ex.notes):
        return False
    inv = ex.invoice
    return bool(
        inv.invoice_number and inv.issue_date and inv.supplier_name
        and inv.total_net is not None and inv.total_tax is not None and inv.total_gross is not None
    )


def _best_text_reading(raw: RawDocument) -> Extraction:
    a = parse_invoice_text(raw.text)
    if not raw.layout_text and _plain_reading_is_complete(a):
        return a
    layout = raw.get_layout_text()
    if not layout:
        return a
    b = parse_invoice_text(layout)
    win, other = (b, a) if b.confidence > a.confidence else (a, b)
    for f in ("invoice_number", "issue_date", "due_date", "supplier_name", "supplier_iban", "supplier_vat_id",
              "supplier_tax_number", "po_number"):
        if getattr(win.invoice, f) in (None, "") and getattr(other.invoice, f) not in (None, ""):
            setattr(win.invoice, f, getattr(other.invoice, f))
    if not win.invoice.is_credit_note and other.invoice.is_credit_note:
        win.invoice.is_credit_note = True
        win.invoice.type_code = other.invoice.type_code
    return win


def extract_document(raw: RawDocument, use_llm: bool = False,
                     llm_caller=None) -> Extraction:
    if raw.kind == "json":
        return extract_json(raw)
    unsupported: Optional[str] = None
    if raw.xml_bytes:
        try:
            return extract_xml(raw.xml_bytes)
        except UnsupportedFormat as exc:
            unsupported = str(exc)
            if not (raw.kind == "pdf" and raw.text):
                return Extraction(method="none", confidence=0.0, unsupported_reason=unsupported)
    if raw.kind in ("pdf", "image") and raw.text:
        if is_delivery_note(raw.text):
            ex = parse_delivery_text(raw.text)
            ex.unsupported_reason = unsupported
            if raw.ocr_used:
                ex.method = "ocr_text"
                ex.notes.append("text recovered via local OCR (verify all fields)")
            return ex
        if unsupported is None and not looks_like_invoice(raw.text):
            return Extraction(method="none", confidence=0.0, not_an_invoice=True)
        ex = _best_text_reading(raw)
        ex.unsupported_reason = unsupported
        if raw.ocr_used:
            ex.method = "ocr_text"
            ex.notes.append("text recovered via local OCR (verify all amounts)")
        if use_llm and ex.confidence < 0.85:
            kwargs = {"caller": llm_caller} if llm_caller else {}
            llm = extract_with_llm(raw.text, **kwargs)
            if llm is not None:
                llm.notes.append(f"regex confidence was {ex.confidence}")
                return llm
        return ex
    return Extraction(method="none", confidence=0.0)
