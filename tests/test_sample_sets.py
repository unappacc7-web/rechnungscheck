"""Lessons from the official sample sets (KoSIT XRechnung suite, FeRD ZUGFeRD 2.5.2, CEN EN16931 examples)."""
from datetime import date, timedelta
from decimal import Decimal as D

from docpipe.extract import extract_xml
from docpipe.models import Invoice, LineItem, Reason, Severity, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.samples import cii_xml
from docpipe.validate import check_invoice

T = date(2026, 12, 10)

# EXTENDED profile: GROUP line 01 = sum of its DETAIL children 0101 + 0102; header counts only the GROUP
GROUPED = """<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100" xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100" xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
<rsm:ExchangedDocument><ram:ID>G-1</ram:ID><ram:TypeCode>380</ram:TypeCode><ram:IssueDateTime><udt:DateTimeString format="102">20261201</udt:DateTimeString></ram:IssueDateTime></rsm:ExchangedDocument>
<rsm:SupplyChainTradeTransaction>
{lines}
<ram:ApplicableHeaderTradeAgreement><ram:SellerTradeParty><ram:Name>Muster GmbH</ram:Name><ram:SpecifiedTaxRegistration><ram:ID schemeID="VA">DE136695976</ram:ID></ram:SpecifiedTaxRegistration></ram:SellerTradeParty></ram:ApplicableHeaderTradeAgreement>
<ram:ApplicableHeaderTradeDelivery/>
<ram:ApplicableHeaderTradeSettlement><ram:InvoiceCurrencyCode>EUR</ram:InvoiceCurrencyCode>
<ram:ApplicableTradeTax><ram:CalculatedAmount>{tax}</ram:CalculatedAmount><ram:TypeCode>VAT</ram:TypeCode><ram:BasisAmount>{net}</ram:BasisAmount><ram:CategoryCode>S</ram:CategoryCode><ram:RateApplicablePercent>19</ram:RateApplicablePercent></ram:ApplicableTradeTax>
<ram:SpecifiedTradeSettlementHeaderMonetarySummation><ram:LineTotalAmount>{net}</ram:LineTotalAmount><ram:TaxBasisTotalAmount>{net}</ram:TaxBasisTotalAmount><ram:TaxTotalAmount currencyID="EUR">{tax}</ram:TaxTotalAmount><ram:GrandTotalAmount>{gross}</ram:GrandTotalAmount><ram:DuePayableAmount>{gross}</ram:DuePayableAmount></ram:SpecifiedTradeSettlementHeaderMonetarySummation>
</ram:ApplicableHeaderTradeSettlement></rsm:SupplyChainTradeTransaction></rsm:CrossIndustryInvoice>"""

LINE = """<ram:IncludedSupplyChainTradeLineItem><ram:AssociatedDocumentLineDocument><ram:LineID>{id}</ram:LineID>{parent}<ram:LineStatusReasonCode>{status}</ram:LineStatusReasonCode></ram:AssociatedDocumentLineDocument>
<ram:SpecifiedTradeProduct><ram:Name>x</ram:Name></ram:SpecifiedTradeProduct>
<ram:SpecifiedLineTradeAgreement><ram:NetPriceProductTradePrice><ram:ChargeAmount>{price}</ram:ChargeAmount></ram:NetPriceProductTradePrice></ram:SpecifiedLineTradeAgreement>
<ram:SpecifiedLineTradeDelivery><ram:BilledQuantity unitCode="C62">{qty}</ram:BilledQuantity></ram:SpecifiedLineTradeDelivery>
<ram:SpecifiedLineTradeSettlement><ram:ApplicableTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>S</ram:CategoryCode><ram:RateApplicablePercent>19</ram:RateApplicablePercent></ram:ApplicableTradeTax>
<ram:SpecifiedTradeSettlementLineMonetarySummation><ram:LineTotalAmount>{total}</ram:LineTotalAmount></ram:SpecifiedTradeSettlementLineMonetarySummation></ram:SpecifiedLineTradeSettlement></ram:IncludedSupplyChainTradeLineItem>"""


def grouped(group_total="100.00", info_line=False):
    parent = "<ram:ParentLineID>01</ram:ParentLineID>"
    lines = (LINE.format(id="0101", parent=parent, status="DETAIL", price="30.00", qty="2", total="60.00")
             + LINE.format(id="0102", parent=parent, status="DETAIL", price="40.00", qty="1", total="40.00")
             + LINE.format(id="01", parent="", status="GROUP", price=group_total, qty="1", total=group_total))
    if info_line:
        lines += LINE.format(id="99", parent="", status="INFORMATION", price="500.00", qty="1", total="500.00")
    return GROUPED.format(lines=lines, net="100.00", tax="19.00", gross="119.00")


def codes(xml):
    return {i.code for i in check_invoice(extract_xml(xml.encode()).invoice, today=T)}


def test_sub_invoice_lines_are_not_double_counted():
    inv = extract_xml(grouped().encode()).invoice
    assert [li.line_status for li in inv.line_items] == ["DETAIL", "DETAIL", "GROUP"]
    assert inv.line_items[0].parent_line_id == "01" and inv.line_items[2].parent_line_id is None
    assert not codes(grouped()) & {Reason.MATH_NET_TOTAL, Reason.MATH_TAX, Reason.MATH_GROSS}


def test_information_lines_are_not_summed():
    assert Reason.MATH_NET_TOTAL not in codes(grouped(info_line=True))


def test_group_that_disagrees_with_its_children_is_flagged():
    xml = grouped(group_total="90.00").replace("<ram:LineTotalAmount>100.00", "<ram:LineTotalAmount>90.00")
    assert Reason.MATH_LINE in codes(xml)


# --- zero-decimal currencies (HUF, JPY): rounded to whole units, 1 unit is not an error -----------------------
def _inv(currency):
    return Invoice(invoice_number="1", issue_date=T, supplier_name="S", supplier_vat_id="DE136695976", currency=currency,
                   total_net=D("10000"), total_tax=D("2700"), total_gross=D("12700.80"), amount_due=D("12700.80"))


def test_whole_unit_rounding_tolerated_for_huf():
    assert Reason.MATH_GROSS not in {i.code for i in check_invoice(_inv("HUF"), today=T)}


def test_same_difference_is_an_error_for_eur():
    assert Reason.MATH_GROSS in {i.code for i in check_invoice(_inv("EUR"), today=T)}


# --- zero-rated (category Z, e.g. photovoltaic since 2023) is a legitimate 0% -------------------------------
def test_zero_rated_category_not_flagged():
    xml = cii_xml(lines=[("", "PV-Anlage", "1", "3273.00", "0")], category="Z", dn_ref=None)
    assert Reason.ZERO_VAT_NO_REASON not in codes(xml)


def test_exempt_category_without_reason_still_flagged():
    xml = cii_xml(lines=[("", "Leistung", "1", "100.00", "0")], dn_ref=None)      # category E, no text
    assert Reason.ZERO_VAT_NO_REASON in codes(xml)


# --- slightly pre-dated invoices are fine, far-future ones are not -----------------------------------------------
def test_future_date_grace_period():
    def issued(delta):
        inv = extract_xml(cii_xml().encode()).invoice
        inv.issue_date = T + timedelta(days=delta); inv.due_date = None
        return {i.code for i in check_invoice(inv, today=T)}
    assert Reason.DATE_INCONSISTENT not in issued(5)
    assert Reason.DATE_INCONSISTENT in issued(30)


# --- XML that is not an invoice at all (pom.xml, Order-X ...) is "unsupported", not "corrupt" ---------------
def test_foreign_xml_goes_to_review_not_reject(inbox, store):
    (inbox / "pom.xml").write_text('<?xml version="1.0"?><project><modelVersion>4.0.0</modelVersion></project>', encoding="utf-8")
    d = process_batch(collect_files(inbox), store)[0]
    assert d.status is Status.NEEDS_REVIEW and {i.code for i in d.issues} == {Reason.UNSUPPORTED_FILE}
