"""Tests for native ZUGFeRD 1.x XML parsing and optional local OCR."""
import io
from decimal import Decimal as D

from pypdf import PdfWriter

from docpipe.extract import extract_xml
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.review_queue import ReviewStore
from docpipe.samples import VALID_IBAN, VALID_VAT
from conftest import make_hybrid_pdf

ZF1_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryDocument xmlns:rsm="urn:ferd:CrossIndustryDocument:invoice:1p0"
    xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:12"
    xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:15">
  <rsm:HeaderExchangedDocument>
    <ram:ID>ZF1-2026-001</ram:ID>
    <ram:TypeCode>380</ram:TypeCode>
    <ram:IssueDateTime><udt:DateTimeString format="102">20261201</udt:DateTimeString></ram:IssueDateTime>
  </rsm:HeaderExchangedDocument>
  <rsm:SpecifiedSupplyChainTradeTransaction>
    <ram:ApplicableSupplyChainTradeAgreement>
      <ram:SellerTradeParty>
        <ram:Name>Alte ZUGFeRD GmbH</ram:Name>
        <ram:SpecifiedTaxRegistration><ram:ID schemeID="VA">{VALID_VAT}</ram:ID></ram:SpecifiedTaxRegistration>
      </ram:SellerTradeParty>
      <ram:BuyerTradeParty><ram:Name>Kunde AG</ram:Name></ram:BuyerTradeParty>
      <ram:BuyerOrderReferencedDocument><ram:ID>PO-900</ram:ID></ram:BuyerOrderReferencedDocument>
    </ram:ApplicableSupplyChainTradeAgreement>
    <ram:ApplicableSupplyChainTradeDelivery>
      <ram:DeliveryNoteReferencedDocument><ram:ID>LS-900</ram:ID></ram:DeliveryNoteReferencedDocument>
    </ram:ApplicableSupplyChainTradeDelivery>
    <ram:ApplicableSupplyChainTradeSettlement>
      <ram:InvoiceCurrencyCode>EUR</ram:InvoiceCurrencyCode>
      <ram:SpecifiedTradeSettlementPaymentMeans>
        <ram:PayeePartyCreditorFinancialAccount><ram:IBANID>{VALID_IBAN}</ram:IBANID></ram:PayeePartyCreditorFinancialAccount>
      </ram:SpecifiedTradeSettlementPaymentMeans>
      <ram:ApplicableTradeTax>
        <ram:CalculatedAmount>19.00</ram:CalculatedAmount>
        <ram:TypeCode>VAT</ram:TypeCode>
        <ram:BasisAmount>100.00</ram:BasisAmount>
        <ram:CategoryCode>S</ram:CategoryCode>
        <ram:ApplicablePercent>19.00</ram:ApplicablePercent>
      </ram:ApplicableTradeTax>
      <ram:SpecifiedTradePaymentTerms>
        <ram:DueDateDateTime><udt:DateTimeString format="102">20261231</udt:DateTimeString></ram:DueDateDateTime>
      </ram:SpecifiedTradePaymentTerms>
      <ram:SpecifiedTradeSettlementMonetarySummation>
        <ram:LineTotalAmount>100.00</ram:LineTotalAmount>
        <ram:TaxBasisTotalAmount>100.00</ram:TaxBasisTotalAmount>
        <ram:TaxTotalAmount currencyID="EUR">19.00</ram:TaxTotalAmount>
        <ram:GrandTotalAmount>119.00</ram:GrandTotalAmount>
        <ram:DuePayableAmount>119.00</ram:DuePayableAmount>
      </ram:SpecifiedTradeSettlementMonetarySummation>
    </ram:ApplicableSupplyChainTradeSettlement>
    <ram:IncludedSupplyChainTradeLineItem>
      <ram:AssociatedDocumentLineDocument><ram:LineID>1</ram:LineID></ram:AssociatedDocumentLineDocument>
      <ram:SpecifiedSupplyChainTradeAgreement>
        <ram:NetPriceProductTradePrice><ram:ChargeAmount>25.00</ram:ChargeAmount></ram:NetPriceProductTradePrice>
      </ram:SpecifiedSupplyChainTradeAgreement>
      <ram:SpecifiedSupplyChainTradeDelivery>
        <ram:BilledQuantity unitCode="C62">4</ram:BilledQuantity>
      </ram:SpecifiedSupplyChainTradeDelivery>
      <ram:SpecifiedSupplyChainTradeSettlement>
        <ram:ApplicableTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>S</ram:CategoryCode><ram:ApplicablePercent>19.00</ram:ApplicablePercent></ram:ApplicableTradeTax>
        <ram:SpecifiedTradeSettlementMonetarySummation><ram:LineTotalAmount>100.00</ram:LineTotalAmount></ram:SpecifiedTradeSettlementMonetarySummation>
      </ram:SpecifiedSupplyChainTradeSettlement>
      <ram:SpecifiedTradeProduct><ram:SellerAssignedID>P-1</ram:SellerAssignedID><ram:Name>Bauteil X</ram:Name></ram:SpecifiedTradeProduct>
    </ram:IncludedSupplyChainTradeLineItem>
  </rsm:SpecifiedSupplyChainTradeTransaction>
</rsm:CrossIndustryDocument>"""


def test_zugferd1_native_extraction_and_approval(inbox):
    ex = extract_xml(ZF1_XML.encode())
    inv = ex.invoice
    assert ex.method == "zugferd1_xml" and ex.confidence == 1.0
    assert inv.invoice_number == "ZF1-2026-001" and inv.supplier_name == "Alte ZUGFeRD GmbH"
    assert inv.po_number == "PO-900" and inv.delivery_note_refs == ["LS-900"]
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("100.00"), D("19.00"), D("119.00"))
    assert len(inv.line_items) == 1 and inv.line_items[0].sku == "P-1"

    (inbox / "zf1.xml").write_text(ZF1_XML, encoding="utf-8")
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"), require_delivery_note=False)[0]
    assert d.status is Status.AUTO_APPROVED


def test_zugferd1_hybrid_pdf_checks_visible_consistency(inbox):
    make_hybrid_pdf(inbox / "zf1_mismatch.pdf", ZF1_XML, ["Rechnung ZF1-2026-001", "Gesamtbetrag 999,00 EUR"])
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"), require_delivery_note=False)[0]
    assert d.extraction.method == "zugferd1_xml"
    assert d.status is Status.NEEDS_REVIEW
    assert Reason.PDF_XML_MISMATCH in {i.code for i in d.issues}


SAMPLE_OCR_TEXT = """Scan Bau GmbH
Rechnungsnummer: SC-2026-44
Rechnungsdatum: 01.12.2026
Nettobetrag: 200,00 EUR
MwSt. 19%: 38,00 EUR
Gesamtbetrag: 238,00 EUR
IBAN: DE89 3704 0044 0532 0130 00
USt-IdNr.: DE136695976"""


def test_ocr_recovers_scanned_pdf_and_always_requires_human_review(inbox):
    w = PdfWriter(); w.add_blank_page(width=300, height=400)
    buf = io.BytesIO(); w.write(buf)
    (inbox / "scan.pdf").write_bytes(buf.getvalue())

    d = process_batch(
        collect_files(inbox), ReviewStore(":memory:"),
        require_delivery_note=False, auto_approve_text=True,  # even with auto_approve_text=True, OCR must review!
        use_ocr=True, ocr_engine=lambda p: SAMPLE_OCR_TEXT,
    )[0]
    assert d.extraction.method == "ocr_text"
    assert d.extraction.invoice.invoice_number == "SC-2026-44"
    assert d.extraction.invoice.total_gross == D("238.00")
    assert d.status is Status.NEEDS_REVIEW
    assert Reason.TEXT_READING_UNVERIFIED in {i.code for i in d.issues}


def test_ocr_recovers_image_invoice_and_never_hard_rejects(inbox):
    (inbox / "photo.png").write_bytes(b"fake-png-bytes")
    bad_math_ocr = SAMPLE_OCR_TEXT.replace("238,00", "999,00")
    d = process_batch(
        collect_files(inbox), ReviewStore(":memory:"),
        require_delivery_note=False, use_ocr=True, ocr_engine=lambda p: bad_math_ocr,
    )[0]
    assert d.extraction.method == "ocr_text"
    assert d.status is Status.NEEDS_REVIEW   # OCR errors never hard-reject
    assert Reason.MATH_GROSS in {i.code for i in d.issues}
