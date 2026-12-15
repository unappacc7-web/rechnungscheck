"""Findings from running non-invoice documents (bank confirmations, tax forms, payment-code letters)."""
import io

import pytest
from pypdf import PdfWriter

from docpipe.extract.textparse import _find_iban, looks_like_invoice
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from conftest import make_text_pdf

V1 = b'<?xml version="1.0"?><rsm:CrossIndustryDocument xmlns:rsm="urn:ferd:CrossIndustryDocument:invoice:1p0"/>'


def run(inbox, store):
    return {d.source: d for d in process_batch(collect_files(inbox), store)}


@pytest.mark.parametrize("text", [
    "Rechnung Nr. 12", "INVOICE 2026-1", "Gutschrift zur Rechnung", "Credit note 5", "Faktura VAT 3/2026",
    "Facture n° 9", "Fattura 7", "Factura 8", "ΤΙΜΟΛΟΓΙΟ ΠΑΡΟΧΗΣ ΥΠΗΡΕΣΙΩΝ", "ΤΙΜΟΛΌΓΙΟ 55", "Πιστωτικό τιμολόγιο",
])
def test_invoice_vocabulary_recognised(text):
    assert looks_like_invoice(text)


@pytest.mark.parametrize("text", [
    "Μεταφορά σε άλλη Τράπεζα / Έμβασμα Ποσό: 800,00 EUR",
    "ΔΗΛΩΣΗ ΦΟΡΟΛΟΓΙΑΣ ΕΙΣΟΔΗΜΑΤΟΣ 2025",
    "Zahlungsbestätigung Überweisung 55,08 EUR Rundfunkbeitrag",
    "Αγαπητοί γονείς, παρακαλούμε η πληρωμή του ποσού",
])
def test_non_invoice_text_not_recognised(text):
    assert not looks_like_invoice(text)


def test_creditor_reference_is_not_an_iban():
    assert _find_iban("Zahlungscode RF76936198000000000027255 bitte angeben") is None
    assert _find_iban("RF22X562722520 und IBAN: DE89 3704 0044 0532 0130 00") == "DE89370400440532013000"


def test_mistyped_iban_is_still_found_so_it_gets_flagged():
    assert _find_iban("IBAN DE89 3704 0044 0532 0130 01") == "DE89370400440532013001"


def test_bank_confirmation_gets_one_clear_message(inbox, store):
    make_text_pdf(inbox / "bank.pdf", ["Zahlungsbestaetigung", "Ueberweisung an Rundfunk ARD ZDF", "Betrag: 55,08 EUR",
                                       "Zahlungscode RF22X562722520"])
    d = run(inbox, store)["bank.pdf"]
    assert d.status is Status.NEEDS_REVIEW and d.doc_type == "unknown"
    assert [i.code for i in d.issues] == [Reason.NOT_AN_INVOICE]          # no MISSING_FIELD spam, no fake IBAN


def test_real_invoice_still_goes_through_text_path(inbox, store):
    make_text_pdf(inbox / "inv.pdf", ["Muster GmbH", "Rechnungsnummer: RE-1", "Rechnungsdatum: 01.12.2026",
                                      "Nettobetrag: 100,00 EUR", "MwSt. 19%: 19,00 EUR", "Gesamtbetrag: 119,00 EUR",
                                      "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976"])
    d = {x.source: x for x in process_batch(collect_files(inbox), store, auto_approve_text=True)}["inv.pdf"]
    assert d.doc_type == "invoice" and d.status is Status.AUTO_APPROVED


def test_pdf_with_unsupported_embedded_xml_is_never_called_not_an_invoice(inbox, store):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO(); c = canvas.Canvas(buf, pagesize=A4); c.drawString(50, 800, "Muster GmbH  Betrag 10,00"); c.save()
    w = PdfWriter(clone_from=io.BytesIO(buf.getvalue())); w.add_attachment("ZUGFeRD-invoice.xml", V1)
    out = io.BytesIO(); w.write(out); (inbox / "v1.pdf").write_bytes(out.getvalue())
    d = run(inbox, store)["v1.pdf"]
    codes = {i.code for i in d.issues}
    assert Reason.UNSUPPORTED_FILE in codes and Reason.NOT_AN_INVOICE not in codes     # it IS an invoice, just old


def test_blank_pdf_still_reports_no_text_layer(inbox, store):
    w = PdfWriter(); w.add_blank_page(width=200, height=200)
    buf = io.BytesIO(); w.write(buf); (inbox / "scan.pdf").write_bytes(buf.getvalue())
    codes = {i.code for i in run(inbox, store)["scan.pdf"].issues}
    assert codes == {Reason.NO_TEXT_LAYER}
