"""Regression tests for v0.3.0 bugfixes, German/DACH edge cases, and performance optimizations."""
from datetime import date
from decimal import Decimal as D

from docpipe.export import export_approved
from docpipe.export.writer import safe_cell
from docpipe.extract import extract_xml
from docpipe.extract.llm import extract_with_llm
from docpipe.extract.textparse import parse_german_decimal, parse_invoice_text
from docpipe.models import Decision, Extraction, Invoice, Reason, Status, VatBreakdown
from docpipe.pipeline import collect_files, process_batch
from docpipe.samples import cii_xml, delivery_note_json
from docpipe.validate.checks import check_invoice, vat_id_status
from docpipe.validate.consistency import amount_forms


def test_unusual_vat_rate_in_vat_breakdown_without_lines_is_flagged():
    inv = Invoice(
        invoice_number="AT-20", issue_date=date(2026, 12, 1), supplier_name="Wien GmbH",
        supplier_vat_id="ATU13585627", total_net=D("100.00"), total_tax=D("20.00"),
        total_gross=D("120.00"), amount_due=D("120.00"),
        vat_breakdown=[VatBreakdown(rate=D("20"), basis=D("100.00"), tax=D("20.00"), category="S")],
    )
    codes = {i.code for i in check_invoice(inv, today=date(2026, 12, 10))}
    assert Reason.UNKNOWN_VAT_RATE in codes


def test_zero_percent_allowance_in_cii_preserves_zero_rate():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
  xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
  xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
<rsm:ExchangedDocument><ram:ID>R-0</ram:ID><ram:TypeCode>380</ram:TypeCode>
<ram:IssueDateTime><udt:DateTimeString format="102">20261201</udt:DateTimeString></ram:IssueDateTime></rsm:ExchangedDocument>
<rsm:SupplyChainTradeTransaction>
<ram:ApplicableHeaderTradeAgreement><ram:SellerTradeParty><ram:Name>Export GmbH</ram:Name></ram:SellerTradeParty></ram:ApplicableHeaderTradeAgreement>
<ram:ApplicableHeaderTradeSettlement><ram:InvoiceCurrencyCode>EUR</ram:InvoiceCurrencyCode>
  <ram:SpecifiedTradeAllowanceCharge>
    <ram:ChargeIndicator><udt:Indicator>true</udt:Indicator></ram:ChargeIndicator>
    <ram:ActualAmount>10.00</ram:ActualAmount><ram:Reason>Export Freight</ram:Reason>
    <ram:CategoryTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>G</ram:CategoryCode>
      <ram:RateApplicablePercent>0</ram:RateApplicablePercent></ram:CategoryTradeTax>
  </ram:SpecifiedTradeAllowanceCharge>
</ram:ApplicableHeaderTradeSettlement></rsm:SupplyChainTradeTransaction></rsm:CrossIndustryInvoice>"""
    ex = extract_xml(xml.encode())
    assert ex.invoice.allowances[0].vat_rate == D("0")


def test_zero_percent_line_in_llm_preserves_zero_rate():
    payload = ('{"invoice_number": "L-1", "total_net": "100.00", "total_tax": "0.00", "total_gross": "100.00", '
               '"line_items": [{"description": "Export", "quantity": "1", "unit_price": "100.00", '
               '"net_amount": "100.00", "vat_rate": "0"}]}')
    ex = extract_with_llm("text", caller=lambda p: payload)
    assert ex.invoice.line_items[0].vat_rate == D("0")


def test_malformed_vat_id_is_invalid_not_unverifiable():
    assert vat_id_status("X") == "invalid"
    assert vat_id_status("12345") == "invalid"
    assert vat_id_status("CHE116281710MWST") == "unknown"


def test_german_whole_euro_and_swiss_apostrophe_decimals():
    assert parse_german_decimal("1.200,-") == D("1200.00")
    assert parse_german_decimal("100,–") == D("100.00")
    assert parse_german_decimal("CHF 1'234.50") == D("1234.50")
    assert parse_german_decimal("$1,234.56") == D("1234.56")
    assert "1.200,-" in amount_forms(D("1200.00"))


def test_vertical_values_before_labels_parses_in_plain_order():
    plain = """INVOICE
# 40100
SuperStore
Dec 30 2012
$112.53
Date
:
Balance Due
:
$104.31
$8.22
$112.53
Subtotal
:
Shipping
:
Total
:"""
    ex = parse_invoice_text(plain)
    inv = ex.invoice
    assert inv.invoice_number == "40100"
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("112.53"), D("0"), D("112.53"))
    assert not any("no consistent" in n for n in ex.notes)


def test_german_whole_euro_invoice_text():
    t = ("Handwerk Nord GmbH\nRechnungsnummer: HN-10\nDatum: 01.12.2026\n"
         "Nettobetrag: 1.000,- €\nMwSt. 19%: 190,- €\nBruttobetrag: 1.190,- €\n"
         "IBAN: DE89 3704 0044 0532 0130 00\nUSt-IdNr.: DE136695976")
    inv = parse_invoice_text(t).invoice
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("1000.00"), D("190.00"), D("1190.00"))


def test_previously_seen_delivery_note_still_matches_new_invoice_on_second_run(inbox, store):
    (inbox / "LS-1001.json").write_text(delivery_note_json(), encoding="utf-8")
    r1 = {d.source: d for d in process_batch(collect_files(inbox), store)}
    assert r1["LS-1001.json"].status is Status.AUTO_APPROVED

    (inbox / "01_clean.xml").write_text(cii_xml(), encoding="utf-8")
    r2 = {d.source: d for d in process_batch(collect_files(inbox), store)}
    assert r2["01_clean.xml"].status is Status.AUTO_APPROVED
    assert Reason.DUPLICATE_FILE in {i.code for i in r2["LS-1001.json"].issues}


def test_in_batch_identical_files_are_flagged_as_duplicate(inbox, store):
    xml = cii_xml(dn_ref=None, lines=[("", "D", "1", "10.00", "19")])
    (inbox / "a.xml").write_text(xml, encoding="utf-8")
    (inbox / "b_copy.xml").write_text(xml, encoding="utf-8")
    r = {d.source: d for d in process_batch(collect_files(inbox), store)}
    assert r["a.xml"].status is Status.AUTO_APPROVED
    assert r["b_copy.xml"].status is Status.REJECTED
    assert Reason.DUPLICATE_FILE in {i.code for i in r["b_copy.xml"].issues}


def test_exports_with_same_tag_never_overwrite(tmp_path):
    inv = Invoice(invoice_number="R-1", total_net=D("10"), total_tax=D("1.90"), total_gross=D("11.90"))
    d = Decision(source="a.xml", sha256="a"*64, doc_type="invoice", status=Status.AUTO_APPROVED,
                 extraction=Extraction(invoice=inv, method="cii_xml"))
    p1, _ = export_approved([d], tmp_path, tag="20261214_120000")
    p2, _ = export_approved([d], tmp_path, tag="20261214_120000")
    assert p1 != p2 and p1.exists() and p2.exists()


def test_safe_cell_neutralises_leading_space_formula():
    assert safe_cell(" =1+1").startswith("'")
    assert safe_cell("\n=CMD()").startswith("'")
