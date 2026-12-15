"""Regression tests for the flaws found in the v0.1 review (false rejects / silent approvals)."""
import json
from decimal import Decimal as D
from datetime import date

from docpipe.cli import main
from docpipe.extract import extract_xml
from docpipe.extract.textparse import parse_invoice_text
from docpipe.models import Reason, Severity, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.samples import cii_xml, delivery_note_json, write_demo_inbox
from docpipe.validate import check_invoice
from conftest import make_text_pdf


def issues(xml, **kw):
    return check_invoice(extract_xml(xml.encode()).invoice, **kw)


def codes(xml, **kw):
    return {i.code for i in issues(xml, **kw)}


def run(inbox, store):
    return {d.source: d for d in process_batch(collect_files(inbox), store)}


# 1. credit notes are never silently approved ------------------------------------------------
def test_cii_credit_note_flagged():
    xml = cii_xml(type_code="381")
    assert extract_xml(xml.encode()).invoice.is_credit_note
    assert Reason.CREDIT_NOTE in codes(xml)


def test_ubl_credit_note_parsed_and_flagged():
    ubl = """<?xml version="1.0"?>
<CreditNote xmlns="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2" xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
<cbc:ID>G-1</cbc:ID><cbc:IssueDate>2026-12-01</cbc:IssueDate>
<cac:LegalMonetaryTotal><cbc:TaxExclusiveAmount>100.00</cbc:TaxExclusiveAmount><cbc:TaxInclusiveAmount>119.00</cbc:TaxInclusiveAmount><cbc:PayableAmount>119.00</cbc:PayableAmount></cac:LegalMonetaryTotal>
<cac:CreditNoteLine><cbc:ID>1</cbc:ID><cbc:CreditedQuantity unitCode="C62">10</cbc:CreditedQuantity><cbc:LineExtensionAmount>100.00</cbc:LineExtensionAmount>
<cac:Item><cbc:Name>x</cbc:Name></cac:Item><cac:Price><cbc:PriceAmount>10.00</cbc:PriceAmount></cac:Price></cac:CreditNoteLine></CreditNote>"""
    inv = extract_xml(ubl.encode()).invoice
    assert inv.is_credit_note and inv.line_items[0].quantity == D("10")      # CreditedQuantity read
    assert Reason.CREDIT_NOTE in {i.code for i in check_invoice(inv)}


def test_credit_note_goes_to_review_not_approved(inbox, store):
    (inbox / "g.xml").write_text(cii_xml(type_code="381", dn_ref=None, lines=[("", "x", "1", "10.00", "19")]),
                                 encoding="utf-8")
    assert run(inbox, store)["g.xml"].status is Status.NEEDS_REVIEW


# 2. currency ----------------------------------------------------------------------------------
def test_non_eur_flagged():
    assert Reason.NON_EUR_CURRENCY in codes(cii_xml(currency="USD"))
    assert Reason.NON_EUR_CURRENCY not in codes(cii_xml())


# 3. foreign VAT IDs ------------------------------------------------------------------------
def test_austrian_vat_id_valid_not_rejected():
    assert codes(cii_xml(vat_id="ATU13585627")) == set()


def test_foreign_vat_id_with_bad_checksum_is_error():
    assert Reason.INVALID_VAT_ID in codes(cii_xml(vat_id="ATU13585628"))


def test_non_eu_vat_id_is_warning_not_error():
    iss = [i for i in issues(cii_xml(vat_id="CHE116281710MWST")) if i.code is Reason.VAT_ID_UNVERIFIABLE]
    assert iss and iss[0].severity is Severity.WARNING


# 4. price per base quantity / line allowances ----------------------------------------------
def test_price_per_100_pieces_not_false_rejected():
    assert codes(cii_xml(lines=[("A", "Schrauben", "100", "25.00", "19", "100")])) == set()


def test_price_per_100_with_wrong_net_still_caught():
    xml = cii_xml(lines=[("A", "Schrauben", "100", "25.00", "19", "100")], override={"line1_net": "2500.00"})
    assert Reason.MATH_LINE in codes(xml)


def test_line_level_allowance_not_false_rejected():
    assert codes(cii_xml(lines=[("A", "Ware", "10", "10.00", "19", "1", "-5.00")])) == set()
    assert codes(cii_xml(lines=[("A", "Ware", "10", "10.00", "19", "1", "3.00")])) == set()


# 5. reverse charge / intra-EU ---------------------------------------------------------------
def test_reverse_charge_not_flagged():
    xml = cii_xml(lines=[("", "Leistung", "1", "100.00", "0")], category="AE",
                  exemption_reason="Reverse Charge", dn_ref=None)
    assert Reason.ZERO_VAT_NO_REASON not in codes(xml)


def test_intra_eu_category_without_text_not_flagged():
    assert Reason.ZERO_VAT_NO_REASON not in codes(cii_xml(lines=[("", "L", "1", "100.00", "0")], category="K"))


def test_plain_zero_vat_still_flagged():
    assert Reason.ZERO_VAT_NO_REASON in codes(cii_xml(lines=[("", "L", "1", "100.00", "0")]))


# 6. text PDF with several VAT rates --------------------------------------------------------
def test_text_two_vat_rates_summed():
    t = ("Muster GmbH\nRechnungsnummer: RE-5\nRechnungsdatum: 01.12.2026\nNetto 19%: 100,00 EUR\nNetto 7%: 100,00 EUR\n"
         "Nettobetrag: 200,00 EUR\nMwSt. 19%: 19,00 EUR\nMwSt. 7%: 7,00 EUR\nGesamtbetrag: 226,00 EUR\n"
         "IBAN: DE89 3704 0044 0532 0130 00\nUSt-IdNr.: DE136695976")
    inv = parse_invoice_text(t).invoice
    assert inv.total_net == D("200.00") and inv.total_tax == D("26.00") and inv.total_gross == D("226.00")
    assert Reason.MATH_GROSS not in {i.code for i in check_invoice(inv)}


def test_text_two_rates_pdf_auto_approves(inbox, store):
    make_text_pdf(inbox / "m.pdf", ["Muster GmbH", "Rechnungsnummer: RE-5", "Rechnungsdatum: 01.12.2026",
                                    "Nettobetrag: 200,00 EUR", "MwSt. 19%: 19,00 EUR", "MwSt. 7%: 7,00 EUR",
                                    "Gesamtbetrag: 226,00 EUR", "IBAN: DE89 3704 0044 0532 0130 00",
                                    "USt-IdNr.: DE136695976"])
    d = {x.source: x for x in process_batch(collect_files(inbox), store, auto_approve_text=True)}["m.pdf"]
    assert d.status is Status.AUTO_APPROVED


# 7. dates ---------------------------------------------------------------------------------------
def test_due_before_issue():
    xml = cii_xml().replace('format="102">20261231', 'format="102">20250101')
    assert Reason.DATE_INCONSISTENT in codes(xml)


def test_future_invoice_date():
    assert Reason.DATE_INCONSISTENT in codes(cii_xml(), today=date(2026, 11, 1))
    assert Reason.DATE_INCONSISTENT not in codes(cii_xml(), today=date(2026, 12, 8))


# 8. human approval reaches the export ----------------------------------------------------------
def test_manual_approval_is_exported(tmp_path, capsys):
    inbox, out = tmp_path / "in", tmp_path / "out"
    write_demo_inbox(inbox)
    main(["run", "--inbox", str(inbox), "--out", str(out)])
    from docpipe.review_queue import ReviewStore
    store = ReviewStore(out / "reviews.db")
    item = next(r for r in store.pending() if r["source"] == "04_overbilled.xml")
    assert main(["review", "approved", str(item["id"]), "--note", "checked", "--db", str(out / "reviews.db"),
                 "--out", str(out)]) == 0
    manual = list(out.glob("approved_*_manual*.csv"))
    assert len(manual) == 1
    text = manual[0].read_text(encoding="utf-8-sig")
    assert "RE-2026-004" in text and "manual" in text
    # rejecting exports nothing
    item2 = next(r for r in store.pending() if r["source"] == "02_math_error.xml")
    main(["review", "rejected", str(item2["id"]), "--db", str(out / "reviews.db"), "--out", str(out)])
    assert len(list(out.glob("approved_*_manual*.csv"))) == 1


# 9. one delivery note, several partial invoices -----------------------------------------------
def _partial(inbox, qtys):
    for n, q in zip("abc", qtys):
        (inbox / f"{n}.xml").write_text(
            cii_xml(number=f"RE-P{n}", po="PO-1", dn_ref="LS-5", lines=[("A-100", "Teil", str(q), "1.00", "19")]),
            encoding="utf-8")
    (inbox / "ls.json").write_text(delivery_note_json("LS-5", "PO-1", lines=[("A-100", "100")]), encoding="utf-8")


def test_partial_invoicing_not_double_counted(inbox, store):
    _partial(inbox, [60, 40])
    r = run(inbox, store)
    for name in ("a.xml", "b.xml"):
        c = {i.code for i in r[name].issues}
        assert Reason.DELIVERY_NOTE_SHARED in c                      # a human is told
        assert not c & {Reason.QTY_OVERBILLED, Reason.QTY_UNDERBILLED, Reason.SKU_NOT_DELIVERED}


def test_partial_invoicing_cumulative_overbilling_caught(inbox, store):
    _partial(inbox, [60, 40, 50])
    r = run(inbox, store)
    assert Reason.QTY_OVERBILLED in {i.code for i in r["c.xml"].issues}      # 60+40+50 > 100
    assert Reason.QTY_OVERBILLED not in {i.code for i in r["a.xml"].issues}
