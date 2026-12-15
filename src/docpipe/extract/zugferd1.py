"""ZUGFeRD 1.x (pre-EN16931 CrossIndustryDocument) XML parser."""
from __future__ import annotations

from decimal import Decimal

from ..models import Allowance, Invoice, LineItem, VatBreakdown
from .xmlutil import dec, dec_at, dec_or, find, findall, parse_date, text

CREDIT_CODES = {"381", "261", "396", "502", "503"}
KLEIN_HINTS = ("§ 19", "§19", "kleinunternehmer", "19 ustg")


def _first_dec(el, *paths: str, default: Decimal = Decimal("0")) -> Decimal:
    for p in paths:
        v = dec_at(el, p)
        if v is not None:
            return v
    return default


def parse_zugferd1(root) -> Invoice:
    inv = Invoice()
    doc = find(root, "HeaderExchangedDocument")
    if doc is not None:
        inv.invoice_number = text(doc, "ID")
        inv.type_code = text(doc, "TypeCode")
        inv.is_credit_note = inv.type_code in CREDIT_CODES
        inv.issue_date = parse_date(text(doc, "IssueDateTime/DateTimeString"))

    tx = find(root, "SpecifiedSupplyChainTradeTransaction")
    if tx is None:
        return inv

    agr = find(tx, "ApplicableSupplyChainTradeAgreement")
    if agr is not None:
        inv.buyer_reference = text(agr, "BuyerReference")
        inv.supplier_name = text(agr, "SellerTradeParty/Name")
        inv.buyer_name = text(agr, "BuyerTradeParty/Name")
        inv.po_number = (text(agr, "BuyerOrderReferencedDocument/IssuerAssignedID")
                         or text(agr, "BuyerOrderReferencedDocument/ID"))
        for reg in findall(agr, "SellerTradeParty/SpecifiedTaxRegistration/ID"):
            scheme = (reg.attrib.get("schemeID") or "").upper()
            value = (reg.text or "").strip()
            if scheme == "VA":
                inv.supplier_vat_id = value
            elif scheme == "FC":
                inv.supplier_tax_number = value

    dlv = find(tx, "ApplicableSupplyChainTradeDelivery")
    if dlv is not None:
        for path in ("DeliveryNoteReferencedDocument/ID",
                     "DeliveryNoteReferencedDocument/IssuerAssignedID",
                     "DespatchAdviceReferencedDocument/IssuerAssignedID",
                     "DespatchAdviceReferencedDocument/ID"):
            for ref in findall(dlv, path):
                if ref.text and ref.text.strip() and ref.text.strip() not in inv.delivery_note_refs:
                    inv.delivery_note_refs.append(ref.text.strip())

    stl = find(tx, "ApplicableSupplyChainTradeSettlement")
    exempt_reasons: list[str] = []
    if stl is not None:
        inv.currency = text(stl, "InvoiceCurrencyCode") or "EUR"
        inv.supplier_iban = text(
            stl, "SpecifiedTradeSettlementPaymentMeans/PayeePartyCreditorFinancialAccount/IBANID")
        inv.due_date = parse_date(
            text(stl, "SpecifiedTradePaymentTerms/DueDateDateTime/DateTimeString"))

        for t in findall(stl, "ApplicableTradeTax"):
            rate = _first_dec(t, "ApplicablePercent", "RateApplicablePercent", default=Decimal("0"))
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
            rate = _first_dec(ac, "CategoryTradeTax/ApplicablePercent",
                              "CategoryTradeTax/RateApplicablePercent", default=Decimal("19"))
            inv.allowances.append(Allowance(
                amount=amount,
                is_charge=(ind == "true"),
                vat_rate=rate,
                reason=text(ac, "Reason") or "",
            ))

        for lc in findall(stl, "SpecifiedLogisticsServiceCharge"):
            amt = dec_at(lc, "AppliedAmount")
            if amt is not None:
                rate = _first_dec(lc, "AppliedTradeTax/ApplicablePercent",
                                  "AppliedTradeTax/RateApplicablePercent", default=Decimal("19"))
                inv.allowances.append(Allowance(
                    amount=amt, is_charge=True, vat_rate=rate,
                    reason=text(lc, "Description") or "Logistics service charge"))

        sm = find(stl, "SpecifiedTradeSettlementMonetarySummation")
        if sm is None:
            sm = find(stl, "SpecifiedTradeSettlementHeaderMonetarySummation")
        if sm is not None:
            inv.total_net = dec_at(sm, "TaxBasisTotalAmount")
            inv.total_tax = dec_at(sm, "TaxTotalAmount")
            inv.total_gross = dec_at(sm, "GrandTotalAmount")
            inv.prepaid = dec_at(sm, "TotalPrepaidAmount")
            inv.rounding_amount = dec_or(dec_at(sm, "RoundingAmount"), Decimal("0"))
            inv.amount_due = dec_at(sm, "DuePayableAmount")

    for i, li in enumerate(findall(tx, "IncludedSupplyChainTradeLineItem"), start=1):
        qty_el = find(li, "SpecifiedSupplyChainTradeDelivery/BilledQuantity")
        if qty_el is None:
            qty_el = find(li, "SpecifiedLineTradeDelivery/BilledQuantity")
        line_stl = find(li, "SpecifiedSupplyChainTradeSettlement")
        if line_stl is None:
            line_stl = find(li, "SpecifiedLineTradeSettlement")
        line_agr = find(li, "SpecifiedSupplyChainTradeAgreement")
        if line_agr is None:
            line_agr = find(li, "SpecifiedLineTradeAgreement")

        adj = Decimal("0")
        net_amount = Decimal("0")
        vat_rate = Decimal("0")
        if line_stl is not None:
            for ac in findall(line_stl, "SpecifiedTradeAllowanceCharge"):
                amt = dec_or(dec_at(ac, "ActualAmount"), Decimal("0"))
                adj += amt if (text(ac, "ChargeIndicator/Indicator") or "").lower() == "true" else -amt
            net_amount = _first_dec(line_stl, "SpecifiedTradeSettlementMonetarySummation/LineTotalAmount",
                                    "SpecifiedTradeSettlementLineMonetarySummation/LineTotalAmount",
                                    default=Decimal("0"))
            vat_rate = _first_dec(line_stl, "ApplicableTradeTax/ApplicablePercent",
                                  "ApplicableTradeTax/RateApplicablePercent", default=Decimal("0"))

        unit_price = Decimal("0")
        base_qty = Decimal("1")
        line_po = None
        if line_agr is not None:
            unit_price = dec_or(dec_at(line_agr, "NetPriceProductTradePrice/ChargeAmount"), Decimal("0"))
            bq = dec_at(line_agr, "NetPriceProductTradePrice/BasisQuantity")
            base_qty = bq if (bq is not None and bq > 0) else Decimal("1")
            line_po = (text(line_agr, "BuyerOrderReferencedDocument/IssuerAssignedID")
                       or text(line_agr, "BuyerOrderReferencedDocument/ID"))

        inv.line_items.append(LineItem(
            position=i,
            line_id=text(li, "AssociatedDocumentLineDocument/LineID"),
            sku=text(li, "SpecifiedTradeProduct/SellerAssignedID"),
            description=text(li, "SpecifiedTradeProduct/Name") or "",
            quantity=dec_or(dec(qty_el.text) if qty_el is not None else None, Decimal("0")),
            unit=(qty_el.attrib.get("unitCode") if qty_el is not None else None),
            unit_price=unit_price,
            price_base_quantity=base_qty,
            line_adjustment=adj,
            net_amount=net_amount,
            vat_rate=vat_rate,
            po_number=line_po,
        ))

    if doc is not None:
        for note in findall(doc, "IncludedNote/Content"):
            if note.text:
                exempt_reasons.append(note.text)

    inv.is_kleinunternehmer = any(
        any(h in r.lower() for h in KLEIN_HINTS) for r in exempt_reasons)
    return inv
