"""Pure deterministic checks. No I/O, no LLM. Each returns a list[Issue]."""
from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from schwifty import IBAN
from stdnum.de import stnr as de_stnr
from stdnum.eu import vat as eu_vat

from .. import config
from ..models import DeliveryNote, Invoice, Issue, Reason, Severity

ERR, WARN = Severity.ERROR, Severity.WARNING
VAT_ID_BASIC_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{4,18}$")


def q(x: Decimal) -> Decimal:
    return x.quantize(config.CENT, rounding=ROUND_HALF_UP)


def close(a: Decimal, b: Decimal, tol: Decimal = config.ROUNDING_TOLERANCE) -> bool:
    return abs(a - b) <= tol


def _issue(code: Reason, sev: Severity, msg: str, field: Optional[str] = None) -> Issue:
    return Issue(code=code, severity=sev, message=msg, field=field)


def is_valid_iban(value: str) -> bool:
    try:
        IBAN(value.replace(" ", ""))
        return True
    except Exception:
        return False


def vat_id_status(value: str) -> str:
    """'ok' | 'invalid' (malformed or bad EU checksum) | 'unknown' (non-EU format not verifiable offline)."""
    v = re.sub(r"[\s.\-]+", "", value).upper()
    if not VAT_ID_BASIC_RE.fullmatch(v):
        return "invalid"
    cc = v[:2]
    known = cc.lower() in eu_vat.MEMBER_STATES or cc == "EL"
    if not known:
        return "unknown"
    try:
        return "ok" if eu_vat.is_valid(v) else "invalid"
    except Exception:
        return "invalid"


def is_valid_vat_id(value: str) -> bool:
    return vat_id_status(value) == "ok"


def is_valid_tax_number(value: str) -> bool:
    try:
        return bool(de_stnr.is_valid(value))
    except Exception:
        return False


def price_rounding_slack(li) -> Decimal:
    exp = li.unit_price.as_tuple().exponent
    places = max(2, -exp if isinstance(exp, int) else 2)
    base = li.price_base_quantity if li.price_base_quantity > 0 else Decimal("1")
    return abs(li.quantity) / base * (Decimal(5) * Decimal(10) ** -(places + 1))


ZERO_DECIMAL_CURRENCIES = {"HUF", "JPY", "KRW", "CLP", "ISK", "VND", "PYG", "UGX", "XAF", "XOF", "XPF"}


def counted_lines(inv: Invoice) -> list:
    return [li for li in inv.line_items
            if not li.parent_line_id and (li.line_status or "").upper() != "INFORMATION"]


EXEMPT_CATEGORIES = {"AE", "K", "G", "O", "Z"}


def check_invoice(inv: Invoice, today: Optional[dt.date] = None) -> list[Issue]:
    out: list[Issue] = []
    today = today or dt.date.today()
    scale = Decimal(100) if (inv.currency or "").upper() in ZERO_DECIMAL_CURRENCIES else Decimal(1)
    TOL, LINE_TOL = config.ROUNDING_TOLERANCE * scale, config.LINE_TOLERANCE * scale

    if inv.is_credit_note:
        out.append(_issue(Reason.CREDIT_NOTE, WARN,
                          f"Credit note (type {inv.type_code}): not auto-processed, handle manually", "type_code"))
    if inv.currency and inv.currency.upper() != "EUR":
        out.append(_issue(Reason.NON_EUR_CURRENCY, WARN, f"Currency is {inv.currency}, not EUR", "currency"))
    if inv.issue_date and inv.due_date and inv.due_date < inv.issue_date:
        out.append(_issue(Reason.DATE_INCONSISTENT, WARN,
                          f"Due date {inv.due_date} is before invoice date {inv.issue_date}", "due_date"))
    if inv.issue_date and inv.issue_date > today + dt.timedelta(days=config.FUTURE_DATE_GRACE_DAYS):
        out.append(_issue(Reason.DATE_INCONSISTENT, WARN,
                          f"Invoice date {inv.issue_date} lies in the future", "issue_date"))

    for name, sev in [("invoice_number", ERR), ("total_gross", ERR), ("total_net", ERR),
                      ("issue_date", WARN), ("supplier_name", WARN)]:
        if getattr(inv, name) in (None, ""):
            out.append(_issue(Reason.MISSING_FIELD, sev, f"Missing required field: {name}", name))

    if inv.total_gross is not None and inv.total_gross == 0 and not inv.line_items:
        out.append(_issue(Reason.ZERO_TOTAL, WARN, "Invoice total is 0.00: empty or placeholder invoice?", "total_gross"))

    odd_rates: set[Decimal] = set()
    for li in inv.line_items:
        base = li.price_base_quantity if li.price_base_quantity > 0 else Decimal("1")
        expected = q(li.quantity * li.unit_price / base + li.line_adjustment)
        if not close(expected, li.net_amount, LINE_TOL + price_rounding_slack(li)):
            out.append(_issue(Reason.MATH_LINE, ERR,
                              f"Line {li.position}: {li.quantity} x {li.unit_price}"
                              f"{' / ' + str(base) if base != 1 else ''}"
                              f"{' + adj ' + str(li.line_adjustment) if li.line_adjustment else ''} = {expected}, "
                              f"document says {li.net_amount}", f"line_items[{li.position}]"))
        if li.vat_rate not in config.KNOWN_VAT_RATES:
            odd_rates.add(li.vat_rate)

    for g in (li for li in inv.line_items if (li.line_status or "").upper() == "GROUP" and li.line_id):
        kids = [c for c in inv.line_items if c.parent_line_id == g.line_id]
        if kids and not close(sum((c.net_amount for c in kids), Decimal("0")), g.net_amount, TOL):
            out.append(_issue(Reason.MATH_LINE, ERR,
                              f"Group line {g.line_id}: sub-lines add up to "
                              f"{sum((c.net_amount for c in kids), Decimal('0'))}, group says {g.net_amount}",
                              f"line_items[{g.position}]"))

    charges = sum((a.amount for a in inv.allowances if a.is_charge), Decimal("0"))
    discounts = sum((a.amount for a in inv.allowances if not a.is_charge), Decimal("0"))

    if inv.line_items and inv.total_net is not None:
        lines_net = sum((li.net_amount for li in counted_lines(inv)), Decimal("0"))
        expected_net = lines_net + charges - discounts
        if not close(expected_net, inv.total_net, TOL):
            out.append(_issue(Reason.MATH_NET_TOTAL, ERR,
                              f"Net total: lines {lines_net} + charges {charges} - discounts {discounts} "
                              f"= {expected_net}, document says {inv.total_net}", "total_net"))

    if inv.vat_breakdown:
        for vb in inv.vat_breakdown:
            if vb.rate not in config.KNOWN_VAT_RATES:
                odd_rates.add(vb.rate)
            expected_tax = q(vb.basis * vb.rate / Decimal("100"))
            if not close(expected_tax, vb.tax, TOL):
                out.append(_issue(Reason.MATH_TAX, ERR,
                                  f"VAT {vb.rate}%: {vb.basis} x rate = {expected_tax}, document says {vb.tax}",
                                  "vat_breakdown"))
        if inv.total_net is not None:
            basis_sum = sum((vb.basis for vb in inv.vat_breakdown), Decimal("0"))
            if not close(basis_sum, inv.total_net, TOL):
                out.append(_issue(Reason.MATH_NET_TOTAL, ERR,
                                  f"VAT bases sum to {basis_sum}, net total is {inv.total_net}", "vat_breakdown"))
        if inv.total_tax is not None:
            tax_sum = sum((vb.tax for vb in inv.vat_breakdown), Decimal("0"))
            if not close(tax_sum, inv.total_tax, TOL):
                out.append(_issue(Reason.MATH_TAX, ERR,
                                  f"VAT lines sum to {tax_sum}, tax total is {inv.total_tax}", "total_tax"))
    elif inv.line_items and inv.total_tax is not None:
        by_rate: dict[Decimal, Decimal] = {}
        for li in counted_lines(inv):
            by_rate[li.vat_rate] = by_rate.get(li.vat_rate, Decimal("0")) + li.net_amount
        for a in inv.allowances:
            by_rate[a.vat_rate] = by_rate.get(a.vat_rate, Decimal("0")) + (a.amount if a.is_charge else -a.amount)
        expected_tax = sum((q(b * r / Decimal("100")) for r, b in by_rate.items()), Decimal("0"))
        if not close(expected_tax, inv.total_tax, TOL):
            out.append(_issue(Reason.MATH_TAX, ERR,
                              f"Expected VAT {expected_tax} from lines, document says {inv.total_tax}", "total_tax"))

    for r in sorted(odd_rates):
        out.append(_issue(Reason.UNKNOWN_VAT_RATE, WARN, f"Unusual VAT rate {r}% (not 19 / 7 / 0)", "vat_rate"))

    if None not in (inv.total_net, inv.total_tax, inv.total_gross):
        if not close(inv.total_net + inv.total_tax, inv.total_gross, TOL):
            out.append(_issue(Reason.MATH_GROSS, ERR,
                              f"Net {inv.total_net} + VAT {inv.total_tax} = {inv.total_net + inv.total_tax}, "
                              f"gross says {inv.total_gross}", "total_gross"))
    if inv.total_gross is not None and inv.amount_due is not None:
        expected_due = inv.total_gross - (inv.prepaid or Decimal("0")) + inv.rounding_amount
        if not close(expected_due, inv.amount_due, TOL):
            if inv.prepaid is None and inv.amount_due < inv.total_gross:
                out.append(_issue(Reason.MATH_PAYABLE, WARN,
                                  f"Payable {inv.amount_due} is lower than gross {inv.total_gross} and no prepaid "
                                  f"amount is stated (prepayment?)", "amount_due"))
            else:
                out.append(_issue(Reason.MATH_PAYABLE, ERR,
                                  f"Gross {inv.total_gross} - prepaid {inv.prepaid or 0} + rounding "
                                  f"{inv.rounding_amount} != payable {inv.amount_due}", "amount_due"))

    if inv.supplier_iban and not is_valid_iban(inv.supplier_iban):
        out.append(_issue(Reason.INVALID_IBAN, ERR, f"IBAN checksum/format invalid: {inv.supplier_iban}", "supplier_iban"))
    if inv.supplier_vat_id:
        st = vat_id_status(inv.supplier_vat_id)
        if st == "invalid":
            out.append(_issue(Reason.INVALID_VAT_ID, ERR, f"VAT ID invalid: {inv.supplier_vat_id}", "supplier_vat_id"))
        elif st == "unknown":
            out.append(_issue(Reason.VAT_ID_UNVERIFIABLE, WARN,
                              f"VAT ID from a country not verifiable offline: {inv.supplier_vat_id}", "supplier_vat_id"))
    german_supplier = not inv.supplier_vat_id or inv.supplier_vat_id.replace(" ", "").upper().startswith("DE")
    if inv.supplier_tax_number and german_supplier and not is_valid_tax_number(inv.supplier_tax_number):
        out.append(_issue(Reason.INVALID_TAX_NUMBER, ERR, f"Steuernummer invalid: {inv.supplier_tax_number}",
                          "supplier_tax_number"))
    if not inv.supplier_vat_id and not inv.supplier_tax_number:
        out.append(_issue(Reason.MISSING_SUPPLIER_TAX_ID, WARN,
                          "Neither USt-IdNr nor Steuernummer: input-VAT deduction at risk", "supplier_vat_id"))

    charged_vat = (inv.total_tax or Decimal("0")) > 0 or any(
        li.vat_rate > 0 for li in inv.line_items)
    if inv.is_kleinunternehmer and charged_vat:
        out.append(_issue(Reason.KLEINUNTERNEHMER_VAT, ERR,
                          "Supplier claims §19 UStG (no VAT) but invoice shows VAT", "is_kleinunternehmer"))
    elif (not inv.is_kleinunternehmer and inv.total_net and inv.total_net > 0
          and inv.total_tax is not None and inv.total_tax == 0):
        explained = any((vb.category or "").upper() in EXEMPT_CATEGORIES or vb.exemption_reason
                        for vb in inv.vat_breakdown)
        if not explained:
            out.append(_issue(Reason.ZERO_VAT_NO_REASON, WARN,
                              "0% VAT without §19 UStG / reverse-charge / exemption note", "total_tax"))
    hard = {Reason.MATH_NET_TOTAL, Reason.MATH_TAX, Reason.MATH_GROSS, Reason.MATH_PAYABLE}
    if not any(i.code in hard and i.severity is ERR for i in out):
        for i in out:
            if i.code is Reason.MATH_LINE and i.severity is ERR:
                i.severity = WARN
                i.message += " (document totals are consistent with the stated line amounts)"
    return out


def check_delivery_note(dn: DeliveryNote) -> list[Issue]:
    out: list[Issue] = []
    if not dn.note_number:
        out.append(_issue(Reason.MISSING_FIELD, WARN, "Delivery note has no number", "note_number"))
    if not dn.lines:
        out.append(_issue(Reason.MISSING_FIELD, WARN, "Delivery note has no readable lines", "lines"))
    for ln in dn.lines:
        if ln.quantity_delivered < 0:
            out.append(_issue(Reason.MISSING_FIELD, WARN, f"Negative delivered quantity for {ln.sku}", "lines"))
    return out
