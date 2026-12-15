"""UN/CEFACT CII parser: ZUGFeRD 2.x, Factur-X, XRechnung (CII syntax)."""
from __future__ import annotations

from decimal import Decimal

from ..models import Allowance, Invoice, LineItem, VatBreakdown
from .xmlutil import dec, dec_at, dec_or, find, findall, parse_date, text

CREDIT_CODES = {"381", "261", "396", "502", "503"}
KLEIN_HINTS = ("§ 19", "§19", "kleinunternehmer", "19 ustg")


def parse_cii(root) -> Invoice:
    inv = Invoice()
    doc = find(root, "ExchangedDocument")
    if doc is not None:
        inv.invoice_number = text(doc, "ID")
        inv.type_code = text(doc, "TypeCode")
        inv.is_credit_note = inv.type_code in CREDIT_CODES
        inv.issue_date = parse_date(text(doc, "IssueDateTime/DateTimeString"))

    tx = find(root, "SupplyChainTradeTransaction")
    if tx is None:
        return inv

    agr = find(tx, "ApplicableHeaderTradeAgreement")
    if agr is not None:
        inv.buyer_reference = text(agr, "BuyerReference")
        inv.supplier_name = text(agr, "SellerTradeParty/Name")
        inv.buyer_name = text(agr, "BuyerTradeParty/Name")
        inv.po_number = text(agr, "BuyerOrderReferencedDocument/IssuerAssignedID")
        for reg in findall(agr, "SellerTradeParty/SpecifiedTaxRegistration/ID"):
            scheme = (reg.attrib.get("schemeID") or "").upper()
            value = (reg.text or "").strip()
            if scheme == "VA":
                inv.supplier_vat_id = value
            elif scheme == "FC":
                inv.supplier_tax_number = value

    dlv = find(tx, "ApplicableHeaderTradeDelivery")
    if dlv is not None:
        for ref in findall(dlv, "DespatchAdviceReferencedDocument/IssuerAssignedID"):
            if ref.text and ref.text.strip():
                inv.delivery_note_refs.append(ref.text.strip())

    stl = find(tx, "ApplicableHeaderTradeSettlement")
    exempt_reasons: list[str] = []
    if stl is not None:
        inv.currency = text(stl, "InvoiceCurrencyCode") or "EUR"
        inv.supplier_iban = text(
            stl, "SpecifiedTradeSettlementPaymentMeans/PayeePartyCreditorFinancialAccount/IBANID")
        inv.due_date = parse_date(
            text(stl, "SpecifiedTradePaymentTerms/DueDateDateTime/DateTimeString"))

        for t in findall(stl, "ApplicableTradeTax"):
            rate = dec_or(dec_at(t, "RateApplicablePercent"), Decimal("0"))
            reason = text(t, "ExemptionReason") or ""
            if reason:
                exempt_reasons.append(reason)
            inv.vat_breakdown.append(VatBreakdown(
                rate=rate,
                basis=dec_or(dec_at(t, "BasisAmount"), Decimal("0")),
                tax=dec_or(dec_at(t, "CalculatedAmount"), Decimal("0")),
                category=text(t, "CategoryCode"),
                exemption_reason=reason or None,
            ))

        for ac in findall(stl, "SpecifiedTradeAllowanceCharge"):
            ind = (text(ac, "ChargeIndicator/Indicator") or "").lower()
            amount = dec_at(ac, "ActualAmount")
            if amount is None:
                continue
            inv.allowances.append(Allowance(
                amount=amount,
                is_charge=(ind == "true"),
                vat_rate=dec_or(dec_at(ac, "CategoryTradeTax/RateApplicablePercent"), Decimal("19")),
                reason=text(ac, "Reason") or "",
            ))

        for lc in findall(stl, "SpecifiedLogisticsServiceCharge"):
            amt = dec_at(lc, "AppliedAmount")
            if amt is not None:
                inv.allowances.append(Allowance(
                    amount=amt, is_charge=True,
                    vat_rate=dec_or(dec_at(lc, "AppliedTradeTax/RateApplicablePercent"), Decimal("19")),
                    reason=text(lc, "Description") or "Logistics service charge"))

        sm = find(stl, "SpecifiedTradeSettlementHeaderMonetarySummation")
        if sm is not None:
            inv.total_net = dec_at(sm, "TaxBasisTotalAmount")
            inv.total_tax = dec_at(sm, "TaxTotalAmount")
            inv.total_gross = dec_at(sm, "GrandTotalAmount")
            inv.prepaid = dec_at(sm, "TotalPrepaidAmount")
            inv.rounding_amount = dec_or(dec_at(sm, "RoundingAmount"), Decimal("0"))
            inv.amount_due = dec_at(sm, "DuePayableAmount")

    for i, li in enumerate(findall(tx, "IncludedSupplyChainTradeLineItem"), start=1):
        qty_el = find(li, "SpecifiedLineTradeDelivery/BilledQuantity")
        adj = Decimal("0")
        for ac in findall(li, "SpecifiedLineTradeSettlement/SpecifiedTradeAllowanceCharge"):
            amt = dec_or(dec_at(ac, "ActualAmount"), Decimal("0"))
            adj += amt if (text(ac, "ChargeIndicator/Indicator") or "").lower() == "true" else -amt
        base_q = dec_at(li, "SpecifiedLineTradeAgreement/NetPriceProductTradePrice/BasisQuantity")
        inv.line_items.append(LineItem(
            position=i,
            line_id=text(li, "AssociatedDocumentLineDocument/LineID"),
            parent_line_id=text(li, "AssociatedDocumentLineDocument/ParentLineID"),
            line_status=(text(li, "AssociatedDocumentLineDocument/LineStatusReasonCode")
                         or text(li, "AssociatedDocumentLineDocument/LineStatusCode")),
            sku=text(li, "SpecifiedTradeProduct/SellerAssignedID"),
            description=text(li, "SpecifiedTradeProduct/Name") or "",
            quantity=dec_or(dec(qty_el.text) if qty_el is not None else None, Decimal("0")),
            unit=(qty_el.attrib.get("unitCode") if qty_el is not None else None),
            unit_price=dec_or(dec_at(li, "SpecifiedLineTradeAgreement/NetPriceProductTradePrice/ChargeAmount"), Decimal("0")),
            price_base_quantity=base_q if (base_q is not None and base_q > 0) else Decimal("1"),
            line_adjustment=adj,
            net_amount=dec_or(dec_at(li, "SpecifiedLineTradeSettlement/SpecifiedTradeSettlementLineMonetarySummation/LineTotalAmount"), Decimal("0")),
            vat_rate=dec_or(dec_at(li, "SpecifiedLineTradeSettlement/ApplicableTradeTax/RateApplicablePercent"), Decimal("0")),
            po_number=text(li, "SpecifiedLineTradeAgreement/BuyerOrderReferencedDocument/IssuerAssignedID"),
        ))

    inv.is_kleinunternehmer = any(
        any(h in r.lower() for h in KLEIN_HINTS) for r in exempt_reasons)
    return inv
