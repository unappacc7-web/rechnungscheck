"""Regression tests for problems found by running the public ZUGFeRD/corpus (real + sample invoices)."""
import io
from datetime import date
from decimal import Decimal as D

from pypdf import PdfWriter

from docpipe.extract import extract_xml
from docpipe.extract.textparse import parse_invoice_text
from docpipe.models import Invoice, LineItem, Reason, Severity, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.samples import VALID_VAT, cii_xml
from docpipe.validate import check_invoice
from conftest import make_text_pdf

T = date(2026, 12, 8)


def inv_codes(inv):
    return {(i.code, i.severity) for i in check_invoice(inv, today=T)}


def mk(net_line="81.90", price="4.10", qty="20", net="81.90", tax="15.56", gross="97.46", due="97.46", **kw):
    return Invoice(invoice_number="1", issue_date=T, supplier_name="S", supplier_vat_id=VALID_VAT,
                   line_items=[LineItem(position=1, sku="", quantity=D(qty), unit_price=D(price),
                                        net_amount=D(net_line), vat_rate=D("19"))],
                   total_net=D(net), total_tax=D(tax), total_gross=D(gross), amount_due=D(due), **kw)


# --- EXTENDED profile freight (SpecifiedLogisticsServiceCharge) ------------------------------------
def test_logistics_service_charge_is_a_charge():
    xml = cii_xml(logistics="15.00")
    inv = extract_xml(xml.encode()).invoice
    assert any(a.is_charge and a.amount == D("15.00") for a in inv.allowances)
    assert not {i.code for i in check_invoice(inv, today=T)} & {Reason.MATH_NET_TOTAL, Reason.MATH_TAX, Reason.MATH_GROSS}


# --- prices are often rounded (4.10 for 4.096): cents-level line deviations are not errors ---------
def test_rounded_unit_price_tolerated():
    assert not {c for c, _ in inv_codes(mk())} & {Reason.MATH_LINE}          # 20 x 4.10 = 82.00 vs 81.90


def test_precise_unit_price_not_tolerated():
    assert Reason.MATH_LINE in {c for c, _ in inv_codes(mk(price="4.1000"))}  # 4 decimals: no rounding excuse


def test_tolerance_is_bounded():
    assert Reason.MATH_LINE in {c for c, _ in inv_codes(mk(net_line="85.00", net="85.00", tax="16.15", gross="101.15", due="101.15"))}


# --- line deviation with consistent totals = warning; with inconsistent totals = error --------------
def test_line_deviation_with_consistent_totals_is_warning():
    codes = inv_codes(mk(price="4.1000", net_line="81.90"))
    assert (Reason.MATH_LINE, Severity.WARNING) in codes and (Reason.MATH_LINE, Severity.ERROR) not in codes


def test_line_deviation_with_inconsistent_totals_is_error():
    codes = inv_codes(mk(price="4.1000", net_line="81.90", gross="500.00", due="500.00"))
    assert (Reason.MATH_LINE, Severity.ERROR) in codes


# --- payable: prepaid unknown vs known, rounding amount ----------------------------------------------
def test_payable_lower_without_prepaid_is_warning_not_error():     # MINIMUM profile case
    codes = inv_codes(mk(due="50.00"))
    assert (Reason.MATH_PAYABLE, Severity.WARNING) in codes and (Reason.MATH_PAYABLE, Severity.ERROR) not in codes


def test_payable_higher_than_gross_is_error():
    assert (Reason.MATH_PAYABLE, Severity.ERROR) in inv_codes(mk(due="150.00"))


def test_payable_with_stated_prepaid_checked_strictly():
    assert Reason.MATH_PAYABLE not in {c for c, _ in inv_codes(mk(due="47.46", prepaid=D("50")))}
    assert (Reason.MATH_PAYABLE, Severity.ERROR) in inv_codes(mk(due="60.00", prepaid=D("50")))


def test_rounding_amount_respected():
    assert Reason.MATH_PAYABLE not in {c for c, _ in inv_codes(mk(due="97.50", rounding_amount=D("0.04")))}


# --- foreign suppliers ---------------------------------------------------------------------------------
def test_foreign_tax_text_not_validated_as_german_steuernummer():
    inv = extract_xml(cii_xml(vat_id="ATU13585627", tax_number="Godkänd för F-skatt").encode()).invoice
    assert Reason.INVALID_TAX_NUMBER not in {i.code for i in check_invoice(inv, today=T)}


def test_unusual_rate_reported_once_not_per_line():
    lines = [(f"S{i}", "x", "1", "10.00", "16") for i in range(5)]
    inv = extract_xml(cii_xml(lines=lines).encode()).invoice
    assert [i.code for i in check_invoice(inv, today=T)].count(Reason.UNKNOWN_VAT_RATE) == 1


# --- real text invoice (Hetzner-style layout): "Industriestr. 25" and "USt. (19 %)" --------------------------
HETZNER_LIKE = """Hetzner Online GmbH Industriestr. 25 | 91710 Gunzenhausen
USt-IdNr. DE136695976  IBAN: DE89 3704 0044 0532 0130 00
Rechnungsnummer: R0005532486
Rechnungsdatum: 19.01.2016
Pos Produkt Menge Preis Netto
1 EQ4 #57811 1 41,1765 € 41,18 €
Netto 87,39 €
USt. (19 %) 16,61 €
Brutto 104,00 €
Fälligkeitsdatum: 22.01.2016"""


def test_text_tax_not_read_from_inside_other_words():
    inv = parse_invoice_text(HETZNER_LIKE).invoice
    assert inv.total_net == D("87.39") and inv.total_tax == D("16.61") and inv.total_gross == D("104.00")
    assert inv.supplier_vat_id == "DE136695976"
    assert Reason.MATH_GROSS not in {i.code for i in check_invoice(inv, today=T)}


# --- scraped text can never hard-reject; structured data can --------------------------------------------
def test_text_misread_cannot_reject(inbox, store):
    make_text_pdf(inbox / "t.pdf", ["Muster GmbH", "Rechnungsnummer: RE-9", "Rechnungsdatum: 01.12.2026",
                                    "Nettobetrag: 100,00 EUR", "MwSt. 19%: 19,00 EUR", "Gesamtbetrag: 777,00 EUR",
                                    "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976"])
    d = {x.source: x for x in process_batch(collect_files(inbox), store)}["t.pdf"]
    assert d.status is Status.NEEDS_REVIEW


# --- unsupported formats are not "corrupt" ---------------------------------------------------------------------
V1 = b'<?xml version="1.0"?><rsm:CrossIndustryDocument xmlns:rsm="urn:ferd:CrossIndustryDocument:invoice:1p0"/>'
FATTURA = b'<?xml version="1.0"?><p:FatturaElettronica xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2"/>'


def test_unsupported_xml_goes_to_review_not_reject(inbox, store):
    (inbox / "v1.xml").write_bytes(V1)
    (inbox / "it.xml").write_bytes(FATTURA)
    r = {d.source: d for d in process_batch(collect_files(inbox), store)}
    for name in ("v1.xml", "it.xml"):
        assert r[name].status is Status.NEEDS_REVIEW
        assert {i.code for i in r[name].issues} == {Reason.UNSUPPORTED_FILE}


def test_pdf_with_unsupported_xml_falls_back_to_text(inbox, store):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO(); c = canvas.Canvas(buf, pagesize=A4)
    c.drawString(50, 800, "Muster GmbH"); c.drawString(50, 780, "Rechnungsnummer: RE-1"); c.save()
    w = PdfWriter(clone_from=io.BytesIO(buf.getvalue())); w.add_attachment("ZUGFeRD-invoice.xml", V1)
    out = io.BytesIO(); w.write(out); (inbox / "v1.pdf").write_bytes(out.getvalue())
    d = {x.source: x for x in process_batch(collect_files(inbox), store)}["v1.pdf"]
    assert d.extraction.method == "pdf_text" and d.status is Status.NEEDS_REVIEW
    assert Reason.UNSUPPORTED_FILE in {i.code for i in d.issues}


def test_truly_corrupt_xml_still_rejected(inbox, store):
    (inbox / "bad.xml").write_text("<broken", encoding="utf-8")
    assert process_batch(collect_files(inbox), store)[0].status is Status.REJECTED


# --- "Rechnungssumme ohne USt." is a NET line, never a tax line (insurance sample: 220 + 220 = 440 looked consistent) ---
def test_net_line_containing_ust_is_not_a_tax_line():
    t = ("Versicherung AG\nRechnung Nr. 1\nPositionssumme 220,00\nRechnungssumme ohne USt. 220,00\nSteuerbetrag in EUR 0\n"
         "Bruttosumme 220,00\nOffene Zahlungen -220,00\nZahlbetrag 440,00")
    inv = parse_invoice_text(t).invoice
    assert (inv.total_net, inv.total_gross) == (D("220.00"), D("220.00")) and inv.total_tax in (None, D("0"))


def test_implausible_tax_ratio_never_reaches_auto_approval():
    t = "Muster GmbH\nRechnung Nr. R-1\nNettosumme 100,00 €\nUmsatzsteuer 100,00 €\nBruttosumme 200,00 €\nIBAN: DE89 3704 0044 0532 0130 00\nUSt-IdNr.: DE136695976\nDatum 01.12.2026"
    ex = parse_invoice_text(t)
    assert ex.confidence <= 0.6 and any("plausible" in n for n in ex.notes)
