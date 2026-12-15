"""UBL 2.1 parser: XRechnung (UBL syntax) and Peppol BIS."""
from __future__ import annotations

from decimal import Decimal

from ..models import Allowance, Invoice, LineItem, VatBreakdown
from .xmlutil import dec, dec_at, dec_or, find, findall, parse_date, text

CREDIT_CODES = {"381", "261", "396", "502", "503"}
KLEIN_HINTS = ("§ 19", "§19", "kleinunternehmer", "19 ustg")


def parse_ubl(root, credit_note: bool = False) -> Invoice:
    inv = Invoice()
    inv.invoice_number = text(root, "ID")
    inv.type_code = text(root, "InvoiceTypeCode") or text(root, "CreditNoteTypeCode")
    inv.is_credit_note = credit_note or inv.type_code in CREDIT_CODES
    inv.issue_date = parse_date(text(root, "IssueDate"))
    inv.due_date = parse_date(text(root, "DueDate"))
    inv.currency = text(root, "DocumentCurrencyCode") or "EUR"
    inv.buyer_reference = text(root, "BuyerReference")
    inv.po_number = text(root, "OrderReference/ID")
    for ref in findall(root, "DespatchDocumentReference/ID"):
        if ref.text and ref.text.strip():
            inv.delivery_note_refs.append(ref.text.strip())

    sup = find(root, "AccountingSupplierParty/Party")
    if sup is not None:
        inv.supplier_name = (text(sup, "PartyLegalEntity/RegistrationName")
                             or text(sup, "PartyName/Name"))
        for pts in findall(sup, "PartyTaxScheme"):
            scheme = (text(pts, "TaxScheme/ID") or "").upper()
            cid = text(pts, "CompanyID")
            if not cid:
                continue
            if scheme == "VAT":
                inv.supplier_vat_id = cid
            else:
                inv.supplier_tax_number = cid
    buyer = find(root, "AccountingCustomerParty/Party")
    if buyer is not None:
        inv.buyer_name = (text(buyer, "PartyLegalEntity/RegistrationName")
                          or text(buyer, "PartyName/Name"))

    inv.supplier_iban = text(root, "PaymentMeans/PayeeFinancialAccount/ID")

    tt = find(root, "TaxTotal")
    exempt_reasons: list[str] = []
    if tt is not None:
        inv.total_tax = dec_at(tt, "TaxAmount")
        for st in findall(tt, "TaxSubtotal"):
            r = text(st, "TaxCategory/TaxExemptionReason")
            if r:
                exempt_reasons.append(r)
            inv.vat_breakdown.append(VatBreakdown(
                rate=dec_or(dec_at(st, "TaxCategory/Percent"), Decimal("0")),
                basis=dec_or(dec_at(st, "TaxableAmount"), Decimal("0")),
                tax=dec_or(dec_at(st, "TaxAmount"), Decimal("0")),
                category=text(st, "TaxCategory/ID"),
                exemption_reason=r,
            ))

    for ac in findall(root, "AllowanceCharge"):
        amount = dec_at(ac, "Amount")
        if amount is None:
            continue
        inv.allowances.append(Allowance(
            amount=amount,
            is_charge=((text(ac, "ChargeIndicator") or "").lower() == "true"),
            vat_rate=dec_or(dec_at(ac, "TaxCategory/Percent"), Decimal("19")),
            reason=text(ac, "AllowanceChargeReason") or "",
        ))

    lm = find(root, "LegalMonetaryTotal")
    if lm is not None:
        inv.total_net = dec_at(lm, "TaxExclusiveAmount")
        inv.total_gross = dec_at(lm, "TaxInclusiveAmount")
        inv.prepaid = dec_at(lm, "PrepaidAmount")
        inv.rounding_amount = dec_or(dec_at(lm, "PayableRoundingAmount"), Decimal("0"))
        inv.amount_due = dec_at(lm, "PayableAmount")

    for i, ln in enumerate(findall(root, "InvoiceLine") + findall(root, "CreditNoteLine"), start=1):
        qty_el = find(ln, "InvoicedQuantity")
        if qty_el is None:
            qty_el = find(ln, "CreditedQuantity")
        adj = Decimal("0")
        for ac in findall(ln, "AllowanceCharge"):
            amt = dec_or(dec_at(ac, "Amount"), Decimal("0"))
            adj += amt if (text(ac, "ChargeIndicator") or "").lower() == "true" else -amt
        base_q = dec_at(ln, "Price/BaseQuantity")
        inv.line_items.append(LineItem(
            position=i,
            sku=text(ln, "Item/SellersItemIdentification/ID"),
            description=text(ln, "Item/Name") or "",
            quantity=dec_or(dec(qty_el.text) if qty_el is not None else None, Decimal("0")),
            unit=(qty_el.attrib.get("unitCode") if qty_el is not None else None),
            unit_price=dec_or(dec_at(ln, "Price/PriceAmount"), Decimal("0")),
            price_base_quantity=base_q if (base_q is not None and base_q > 0) else Decimal("1"),
            line_adjustment=adj,
            net_amount=dec_or(dec_at(ln, "LineExtensionAmount"), Decimal("0")),
            vat_rate=dec_or(dec_at(ln, "Item/ClassifiedTaxCategory/Percent"), Decimal("0")),
        ))

    inv.is_kleinunternehmer = any(
        any(h in r.lower() for h in KLEIN_HINTS) for r in exempt_reasons)
    return inv
