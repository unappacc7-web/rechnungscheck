from decimal import Decimal as D

import pytest

from docpipe.extract import extract_xml
from docpipe.models import Invoice, LineItem, Reason, Severity
from docpipe.samples import BAD_IBAN, VALID_STNR, VALID_VAT, cii_xml
from docpipe.validate import check_invoice
from docpipe.validate.checks import is_valid_iban, is_valid_tax_number, is_valid_vat_id


def codes(xml_or_inv):
    inv = xml_or_inv if isinstance(xml_or_inv, Invoice) else extract_xml(xml_or_inv.encode()).invoice
    return {i.code for i in check_invoice(inv)}


def test_clean_invoice_has_no_issues():
    assert codes(cii_xml()) == set()


def test_shipping_and_discount_clean():
    assert codes(cii_xml(shipping="6.90", discount="5.00")) == set()


def test_mixed_vat_rates_clean():
    lines = [("A", "Ware", "10", "10.00", "19"), ("B", "Buch", "2", "20.00", "7")]
    assert codes(cii_xml(lines=lines)) == set()


def test_line_math_error():
    assert Reason.MATH_LINE in codes(cii_xml(override={"line1_net": "26.00"}))


def test_gross_math_error():
    assert Reason.MATH_GROSS in codes(cii_xml(override={"gross": "100.00"}))


def test_tax_math_error():
    c = codes(cii_xml(override={"tax_19": "14.00", "tax": "14.00", "gross": "84.00"}))
    assert Reason.MATH_TAX in c


def test_net_total_error():
    assert Reason.MATH_NET_TOTAL in codes(cii_xml(override={"net": "71.00"}))


def test_payable_error():
    assert Reason.MATH_PAYABLE in codes(cii_xml(override={"due": "1.00"}))


def test_rounding_tolerance_is_two_cents_not_more():
    inv = extract_xml(cii_xml().encode()).invoice
    inv.total_gross = inv.total_gross + D("0.02"); inv.amount_due = inv.total_gross
    assert Reason.MATH_GROSS not in {i.code for i in check_invoice(inv)}
    inv.total_gross += D("0.01"); inv.amount_due = inv.total_gross
    assert Reason.MATH_GROSS in {i.code for i in check_invoice(inv)}


def test_decimal_precision_no_float_artifacts():
    inv = Invoice(invoice_number="1", total_net=D("0.30"), total_tax=D("0.06"), total_gross=D("0.36"),
                  amount_due=D("0.36"), supplier_vat_id=VALID_VAT, supplier_name="S", issue_date="2026-01-01",
                  line_items=[LineItem(position=1, quantity=D("3"), unit_price=D("0.10"), net_amount=D("0.30"),
                                       vat_rate=D("19"))])
    assert Reason.MATH_LINE not in {i.code for i in check_invoice(inv)}


def test_invalid_iban_is_error():
    issues = check_invoice(extract_xml(cii_xml(iban=BAD_IBAN).encode()).invoice)
    bad = [i for i in issues if i.code is Reason.INVALID_IBAN]
    assert bad and bad[0].severity is Severity.ERROR


def test_invalid_vat_id():
    assert Reason.INVALID_VAT_ID in codes(cii_xml(vat_id="DE136695977"))


def test_invalid_tax_number():
    assert Reason.INVALID_TAX_NUMBER in codes(cii_xml(vat_id=None, tax_number="12/345"))


def test_missing_supplier_ids_is_warning():
    issues = check_invoice(extract_xml(cii_xml(vat_id=None).encode()).invoice)
    m = [i for i in issues if i.code is Reason.MISSING_SUPPLIER_TAX_ID]
    assert m and m[0].severity is Severity.WARNING


def test_kleinunternehmer_valid():
    xml = cii_xml(vat_id=None, tax_number=VALID_STNR, kleinunternehmer=True,
                  lines=[("", "Beratung", "2", "60.00", "0")])
    assert codes(xml) == set()


def test_kleinunternehmer_charging_vat_is_error():
    xml = cii_xml(vat_id=None, tax_number=VALID_STNR, kleinunternehmer=True,
                  lines=[("", "Beratung", "2", "60.00", "19")])
    assert Reason.KLEINUNTERNEHMER_VAT in codes(xml)


def test_zero_vat_without_reason_warns():
    xml = cii_xml(lines=[("A", "x", "1", "10.00", "0")])
    assert Reason.ZERO_VAT_NO_REASON in codes(xml)


def test_unknown_vat_rate_warns():
    xml = cii_xml(lines=[("A", "x", "1", "10.00", "16")])
    assert Reason.UNKNOWN_VAT_RATE in codes(xml)


def test_missing_required_fields():
    assert Reason.MISSING_FIELD in codes(Invoice())


@pytest.mark.parametrize("fn,good,bad", [
    (is_valid_iban, "DE89 3704 0044 0532 0130 00", BAD_IBAN),
    (is_valid_vat_id, "DE 136695976", "DE000000000"),
    (is_valid_tax_number, VALID_STNR, "12/345"),
])
def test_id_helpers(fn, good, bad):
    assert fn(good) and not fn(bad)
