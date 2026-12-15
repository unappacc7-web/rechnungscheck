"""Synthetic fixtures (no real customer data). Used by tests and `docpipe demo`."""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Optional

D = Decimal
VALID_VAT = "DE136695976"
VALID_STNR = "181/815/08155"
VALID_IBAN = "DE89370400440532013000"
BAD_IBAN = "DE89370400440532013001"


def _q(x: Decimal) -> Decimal:
    return x.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def cii_xml(number="RE-2026-001", date="20261201", supplier="Muster Bau GmbH",
            vat_id: Optional[str] = VALID_VAT, tax_number: Optional[str] = None, iban=VALID_IBAN,
            po="PO-4711", dn_ref: Optional[str] = "LS-1001", lines=None,
            shipping: Optional[str] = None, discount: Optional[str] = None,
            kleinunternehmer=False, override: Optional[dict] = None,
            type_code="380", currency="EUR", category: Optional[str] = None, logistics: Optional[str] = None,
            exemption_reason: Optional[str] = None) -> str:
    """Build a ZUGFeRD/Factur-X-style CII invoice whose totals are correct unless `override` says otherwise."""
    lines = lines or [("A-100", "Schrauben M8", "100", "0.25", "19"), ("B-200", "Dichtband", "10", "4.50", "19")]
    ov = override or {}
    basis: dict[Decimal, Decimal] = {}
    line_xml, line_total = [], D("0")
    for i, ln in enumerate(lines, start=1):
        sku, name, qty, price, rate = ln[:5]
        base = D(ln[5]) if len(ln) > 5 else D("1")        # price per `base` units (e.g. per 100 pcs)
        adj = D(ln[6]) if len(ln) > 6 else D("0")         # line-level charge (+) / allowance (-)
        net = _q(D(qty) * D(price) / base + adj)
        base_xml = f'<ram:BasisQuantity unitCode="C62">{base}</ram:BasisQuantity>' if base != 1 else ""
        adj_xml = (f"<ram:SpecifiedTradeAllowanceCharge><ram:ChargeIndicator><udt:Indicator>{'true' if adj > 0 else 'false'}"
                   f"</udt:Indicator></ram:ChargeIndicator><ram:ActualAmount>{abs(adj)}</ram:ActualAmount>"
                   f"<ram:Reason>Zeilenrabatt</ram:Reason></ram:SpecifiedTradeAllowanceCharge>") if adj != 0 else ""
        net_str = ov.get(f"line{i}_net", str(net))
        line_total += net
        basis[D(rate)] = basis.get(D(rate), D("0")) + net
        line_xml.append(f"""<ram:IncludedSupplyChainTradeLineItem>
<ram:AssociatedDocumentLineDocument><ram:LineID>{i}</ram:LineID></ram:AssociatedDocumentLineDocument>
<ram:SpecifiedTradeProduct><ram:SellerAssignedID>{sku}</ram:SellerAssignedID><ram:Name>{name}</ram:Name></ram:SpecifiedTradeProduct>
<ram:SpecifiedLineTradeAgreement><ram:NetPriceProductTradePrice><ram:ChargeAmount>{price}</ram:ChargeAmount>{base_xml}</ram:NetPriceProductTradePrice></ram:SpecifiedLineTradeAgreement>
<ram:SpecifiedLineTradeDelivery><ram:BilledQuantity unitCode="C62">{qty}</ram:BilledQuantity></ram:SpecifiedLineTradeDelivery>
<ram:SpecifiedLineTradeSettlement><ram:ApplicableTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>{'E' if D(rate) == 0 else 'S'}</ram:CategoryCode><ram:RateApplicablePercent>{rate}</ram:RateApplicablePercent></ram:ApplicableTradeTax>
{adj_xml}<ram:SpecifiedTradeSettlementLineMonetarySummation><ram:LineTotalAmount>{net_str}</ram:LineTotalAmount></ram:SpecifiedTradeSettlementLineMonetarySummation></ram:SpecifiedLineTradeSettlement>
</ram:IncludedSupplyChainTradeLineItem>""")

    ac_xml, charge_total, disc_total = "", D("0"), D("0")
    if shipping:
        s = D(shipping); charge_total += s
        basis[D("19")] = basis.get(D("19"), D("0")) + s
        ac_xml += f"<ram:SpecifiedTradeAllowanceCharge><ram:ChargeIndicator><udt:Indicator>true</udt:Indicator></ram:ChargeIndicator><ram:ActualAmount>{s}</ram:ActualAmount><ram:Reason>Versandkosten</ram:Reason><ram:CategoryTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>S</ram:CategoryCode><ram:RateApplicablePercent>19</ram:RateApplicablePercent></ram:CategoryTradeTax></ram:SpecifiedTradeAllowanceCharge>"
    if discount:
        s = D(discount); disc_total += s
        basis[D("19")] = basis.get(D("19"), D("0")) - s
        ac_xml += f"<ram:SpecifiedTradeAllowanceCharge><ram:ChargeIndicator><udt:Indicator>false</udt:Indicator></ram:ChargeIndicator><ram:ActualAmount>{s}</ram:ActualAmount><ram:Reason>Rabatt</ram:Reason><ram:CategoryTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>S</ram:CategoryCode><ram:RateApplicablePercent>19</ram:RateApplicablePercent></ram:CategoryTradeTax></ram:SpecifiedTradeAllowanceCharge>"

    if logistics:   # EXTENDED profile: freight is expressed as SpecifiedLogisticsServiceCharge
        s_ = D(logistics); charge_total += s_
        basis[D("19")] = basis.get(D("19"), D("0")) + s_
        ac_xml += (f"<ram:SpecifiedLogisticsServiceCharge><ram:Description>Transportkosten</ram:Description>"
                   f"<ram:AppliedAmount>{s_}</ram:AppliedAmount><ram:AppliedTradeTax><ram:TypeCode>VAT</ram:TypeCode>"
                   f"<ram:CategoryCode>S</ram:CategoryCode><ram:RateApplicablePercent>19</ram:RateApplicablePercent>"
                   f"</ram:AppliedTradeTax></ram:SpecifiedLogisticsServiceCharge>")

    tax_xml, tax_total = "", D("0")
    for rate, b in sorted(basis.items()):
        t = _q(b * rate / D("100")); tax_total += t
        exempt = ""
        if kleinunternehmer:
            exempt = "<ram:ExemptionReason>Kein Steuerausweis gemäß § 19 UStG (Kleinunternehmer)</ram:ExemptionReason>"
        elif exemption_reason and rate == 0:
            exempt = f"<ram:ExemptionReason>{exemption_reason}</ram:ExemptionReason>"
        tax_xml += (f"<ram:ApplicableTradeTax><ram:CalculatedAmount>{ov.get('tax_' + str(rate), t)}</ram:CalculatedAmount>"
                    f"<ram:TypeCode>VAT</ram:TypeCode>{exempt}<ram:BasisAmount>{_q(b)}</ram:BasisAmount>"
                    f"<ram:CategoryCode>{(category or 'E') if rate == 0 else 'S'}</ram:CategoryCode>"
                    f"<ram:RateApplicablePercent>{rate}</ram:RateApplicablePercent></ram:ApplicableTradeTax>")

    net_total = _q(line_total + charge_total - disc_total)
    gross = _q(net_total + tax_total)
    reg = ""
    if vat_id:
        reg += f'<ram:SpecifiedTaxRegistration><ram:ID schemeID="VA">{vat_id}</ram:ID></ram:SpecifiedTaxRegistration>'
    if tax_number:
        reg += f'<ram:SpecifiedTaxRegistration><ram:ID schemeID="FC">{tax_number}</ram:ID></ram:SpecifiedTaxRegistration>'
    dn = f"<ram:DespatchAdviceReferencedDocument><ram:IssuerAssignedID>{dn_ref}</ram:IssuerAssignedID></ram:DespatchAdviceReferencedDocument>" if dn_ref else ""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100" xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100" xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
<rsm:ExchangedDocument><ram:ID>{number}</ram:ID><ram:TypeCode>{type_code}</ram:TypeCode><ram:IssueDateTime><udt:DateTimeString format="102">{date}</udt:DateTimeString></ram:IssueDateTime></rsm:ExchangedDocument>
<rsm:SupplyChainTradeTransaction>
{''.join(line_xml)}
<ram:ApplicableHeaderTradeAgreement><ram:SellerTradeParty><ram:Name>{supplier}</ram:Name>{reg}</ram:SellerTradeParty><ram:BuyerTradeParty><ram:Name>Käufer AG</ram:Name></ram:BuyerTradeParty><ram:BuyerOrderReferencedDocument><ram:IssuerAssignedID>{po}</ram:IssuerAssignedID></ram:BuyerOrderReferencedDocument></ram:ApplicableHeaderTradeAgreement>
<ram:ApplicableHeaderTradeDelivery>{dn}</ram:ApplicableHeaderTradeDelivery>
<ram:ApplicableHeaderTradeSettlement><ram:InvoiceCurrencyCode>{currency}</ram:InvoiceCurrencyCode>
<ram:SpecifiedTradeSettlementPaymentMeans><ram:TypeCode>58</ram:TypeCode><ram:PayeePartyCreditorFinancialAccount><ram:IBANID>{iban}</ram:IBANID></ram:PayeePartyCreditorFinancialAccount></ram:SpecifiedTradeSettlementPaymentMeans>
{tax_xml}{ac_xml}
<ram:SpecifiedTradePaymentTerms><ram:DueDateDateTime><udt:DateTimeString format="102">20261231</udt:DateTimeString></ram:DueDateDateTime></ram:SpecifiedTradePaymentTerms>
<ram:SpecifiedTradeSettlementHeaderMonetarySummation><ram:LineTotalAmount>{_q(line_total)}</ram:LineTotalAmount><ram:ChargeTotalAmount>{_q(charge_total)}</ram:ChargeTotalAmount><ram:AllowanceTotalAmount>{_q(disc_total)}</ram:AllowanceTotalAmount><ram:TaxBasisTotalAmount>{ov.get('net', net_total)}</ram:TaxBasisTotalAmount><ram:TaxTotalAmount currencyID="EUR">{ov.get('tax', _q(tax_total))}</ram:TaxTotalAmount><ram:GrandTotalAmount>{ov.get('gross', gross)}</ram:GrandTotalAmount><ram:DuePayableAmount>{ov.get('due', ov.get('gross', gross))}</ram:DuePayableAmount></ram:SpecifiedTradeSettlementHeaderMonetarySummation>
</ram:ApplicableHeaderTradeSettlement>
</rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>"""


def delivery_note_json(number="LS-1001", po="PO-4711", supplier="Muster Bau GmbH", lines=None) -> str:
    lines = lines or [("A-100", "100"), ("B-200", "10")]
    return json.dumps({"doc_type": "delivery_note", "note_number": number, "po_number": po,
                       "supplier_name": supplier, "date": "2026-11-28",
                       "lines": [{"sku": s, "quantity_delivered": q} for s, q in lines]}, indent=2)


def write_demo_inbox(inbox: Path) -> list[str]:
    """Create 8 synthetic documents covering the main outcomes. Returns the file names."""
    inbox.mkdir(parents=True, exist_ok=True)
    files = {
        "01_clean_invoice.xml": cii_xml(),
        "02_math_error.xml": cii_xml(number="RE-2026-002", po="PO-4720", dn_ref=None, override={"gross": "999.99"}),
        "03_bad_iban.xml": cii_xml(number="RE-2026-003", po="PO-4730", dn_ref=None, iban=BAD_IBAN),
        "04_overbilled.xml": cii_xml(number="RE-2026-004", po="PO-4712", dn_ref="LS-1002",
                                     lines=[("A-100", "Schrauben M8", "150", "0.25", "19")]),
        "05_kleinunternehmer_ok.xml": cii_xml(number="K-77", supplier="Klein Service", vat_id=None,
                                              tax_number=VALID_STNR, po="PO-9", dn_ref=None,
                                              lines=[("", "Beratung 2h", "2", "60.00", "0")], kleinunternehmer=True),
        "06_shipping_discount.xml": cii_xml(number="RE-2026-006", po="PO-4713", dn_ref="LS-1003",
                                            lines=[("C-300", "Kabel 5m", "20", "3.20", "19")],
                                            shipping="6.90", discount="5.00"),
        "07_corrupt.xml": "<broken><xml",
        "LS-1001.json": delivery_note_json(),
        "LS-1002.json": delivery_note_json("LS-1002", "PO-4712", lines=[("A-100", "120")]),
        "LS-1003.json": delivery_note_json("LS-1003", "PO-4713", lines=[("C-300", "20")]),
    }
    for name, content in files.items():
        (inbox / name).write_text(content, encoding="utf-8")
    return sorted(files)
