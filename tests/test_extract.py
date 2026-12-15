from decimal import Decimal

import pytest

from docpipe.extract import extract_xml
from docpipe.extract.textparse import parse_german_decimal, parse_invoice_text, parse_delivery_text
from docpipe.ingest import load_document
from docpipe.samples import cii_xml, VALID_STNR
from conftest import make_pdf_with_xml, make_text_pdf


@pytest.mark.parametrize("raw,expected", [
    ("1.234,56", "1234.56"), ("1234,56", "1234.56"), ("12,5", "12.5"), ("1,234.56", "1234.56"),
    ("1.234", "1234"), ("12.50", "12.50"), ("1.234,56 €", "1234.56"), ("-5,00", "-5.00"),
])
def test_german_decimal(raw, expected):
    assert parse_german_decimal(raw) == Decimal(expected)


def test_german_decimal_garbage():
    assert parse_german_decimal("abc") is None


def test_cii_parse_core_fields():
    ex = extract_xml(cii_xml().encode())
    inv = ex.invoice
    assert ex.method == "cii_xml" and ex.confidence == 1.0
    assert inv.invoice_number == "RE-2026-001"
    assert inv.supplier_vat_id == "DE136695976"
    assert inv.po_number == "PO-4711" and inv.delivery_note_refs == ["LS-1001"]
    assert len(inv.line_items) == 2 and inv.line_items[0].sku == "A-100"
    assert inv.total_net == Decimal("70.00") and inv.total_gross == Decimal("83.30")
    assert isinstance(inv.total_net, Decimal)


def test_cii_allowances_and_klein():
    ex = extract_xml(cii_xml(shipping="6.90", discount="5.00").encode())
    inv = ex.invoice
    assert {a.is_charge for a in inv.allowances} == {True, False}
    ex = extract_xml(cii_xml(vat_id=None, tax_number=VALID_STNR, kleinunternehmer=True,
                             lines=[("", "x", "1", "10.00", "0")]).encode())
    assert ex.invoice.is_kleinunternehmer and ex.invoice.supplier_tax_number == VALID_STNR


def test_ubl_parse():
    ubl = """<?xml version="1.0"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
<cbc:ID>X-1</cbc:ID><cbc:IssueDate>2026-12-01</cbc:IssueDate><cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>
<cbc:BuyerReference>04011000-12345-34</cbc:BuyerReference>
<cac:AccountingSupplierParty><cac:Party><cac:PartyLegalEntity><cbc:RegistrationName>Sup GmbH</cbc:RegistrationName></cac:PartyLegalEntity>
<cac:PartyTaxScheme><cbc:CompanyID>DE136695976</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme></cac:Party></cac:AccountingSupplierParty>
<cac:PaymentMeans><cac:PayeeFinancialAccount><cbc:ID>DE89370400440532013000</cbc:ID></cac:PayeeFinancialAccount></cac:PaymentMeans>
<cac:TaxTotal><cbc:TaxAmount>19.00</cbc:TaxAmount><cac:TaxSubtotal><cbc:TaxableAmount>100.00</cbc:TaxableAmount><cbc:TaxAmount>19.00</cbc:TaxAmount><cac:TaxCategory><cbc:Percent>19</cbc:Percent></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>
<cac:LegalMonetaryTotal><cbc:TaxExclusiveAmount>100.00</cbc:TaxExclusiveAmount><cbc:TaxInclusiveAmount>119.00</cbc:TaxInclusiveAmount><cbc:PayableAmount>119.00</cbc:PayableAmount></cac:LegalMonetaryTotal>
<cac:InvoiceLine><cbc:ID>1</cbc:ID><cbc:InvoicedQuantity unitCode="C62">10</cbc:InvoicedQuantity><cbc:LineExtensionAmount>100.00</cbc:LineExtensionAmount>
<cac:Item><cbc:Name>Ding</cbc:Name><cac:SellersItemIdentification><cbc:ID>S-1</cbc:ID></cac:SellersItemIdentification><cac:ClassifiedTaxCategory><cbc:Percent>19</cbc:Percent></cac:ClassifiedTaxCategory></cac:Item>
<cac:Price><cbc:PriceAmount>10.00</cbc:PriceAmount></cac:Price></cac:InvoiceLine></Invoice>"""
    ex = extract_xml(ubl.encode())
    inv = ex.invoice
    assert ex.method == "ubl_xml"
    assert inv.buyer_reference == "04011000-12345-34"   # Leitweg-ID kept as routing id
    assert inv.supplier_vat_id == "DE136695976" and inv.total_gross == Decimal("119.00")
    assert inv.line_items[0].sku == "S-1" and inv.line_items[0].unit_price == Decimal("10.00")


def test_xxe_is_blocked():
    evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]><Invoice>&a;</Invoice>'
    with pytest.raises(Exception):
        extract_xml(evil)


def test_unknown_root_rejected():
    with pytest.raises(ValueError):
        extract_xml(b"<Foo/>")


def test_pdf_embedded_xml_is_found(tmp_path):
    pdf = make_pdf_with_xml(tmp_path / "a.pdf", cii_xml())
    raw = load_document(pdf)
    assert raw.xml_bytes and b"CrossIndustryInvoice" in raw.xml_bytes


def test_pdf_text_invoice_regex(tmp_path):
    pdf = make_text_pdf(tmp_path / "r.pdf", [
        "Muster GmbH", "Rechnungsnummer: RE-2026-077", "Rechnungsdatum: 01.12.2026",
        "Zahlbar bis: 31.12.2026", "Nettobetrag: 1.000,00 EUR", "MwSt. 19%: 190,00 EUR",
        "Gesamtbetrag: 1.190,00 EUR", "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976"])
    raw = load_document(pdf)
    ex = parse_invoice_text(raw.text)
    inv = ex.invoice
    assert inv.invoice_number == "RE-2026-077"
    assert inv.total_net == Decimal("1000.00") and inv.total_tax == Decimal("190.00")
    assert inv.total_gross == Decimal("1190.00")
    assert inv.supplier_iban == "DE89370400440532013000"
    assert str(inv.issue_date) == "2026-12-01" and str(inv.due_date) == "2026-12-31"
    assert ex.confidence >= 0.85


def test_pdf_text_missing_fields_lower_confidence():
    ex = parse_invoice_text("Rechnung\nNettobetrag: 10,00")
    assert ex.confidence < 0.5


def test_delivery_note_text():
    ex = parse_delivery_text("Lieferschein Nr: LS-9\nDatum: 02.12.2026\nBestellnummer: PO-1\n"
                             "A-100 Schrauben M8 100 Stk\nB-200 Dichtband 10 Stk\n")
    dn = ex.delivery_note
    assert dn.note_number == "LS-9" and dn.po_number == "PO-1"
    assert [(l.sku, l.quantity_delivered) for l in dn.lines] == [("A-100", Decimal("100")), ("B-200", Decimal("10"))]
