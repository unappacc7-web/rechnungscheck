"""Text-only reader: layouts seen in public sample sets and in the first real-world runs (synthetic text, no real data)."""
from decimal import Decimal as D

import pytest

from docpipe.cli import main
from docpipe.extract.textparse import parse_invoice_text
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.review_queue import ReviewStore
from docpipe.validate import check_invoice
from conftest import make_text_pdf


def read(text):
    return parse_invoice_text(text).invoice


# rate printed BEFORE the tax label, two rates, total tax = sum, "Nettosumme/Bruttosumme" (typical invoicing tools)
MODERN = """Musterbau GmbH
Rechnung Nr. RE-2026-0042
Datum 02.03.2026
Zahlbar bis 16.03.2026
1 Beratung 1 Pauschale 1.200,00 € 19 % 1.200,00 €
2 Schulung 4 Stunden 90,00 € 19 % 360,00 €
3 Handbuch 10 Stück 12,50 € 7 % 125,00 €
Nettosumme 1.685,00 €
19 % Umsatzsteuer 296,40 €
7 % Umsatzsteuer 8,75 €
Bruttosumme 1.990,15 €
Steuernummer: 12/345/67890 · USt-IdNr.: DE136695976
IBAN: DE02 1203 0000 0000 2020 51"""

# XML-visualiser style: date before the number, tax breakdown as a table row, "Belegsummen"
VISUALISER = """Handelsrechnung (380) 05.03.2018   Nr. 471102   vom
USt.-Id.-Nr.: DE136695976
Umsatzsteuer (S) 275,00 7 19,25
Umsatzsteuer (S) 198,00 19 37,62
Belegsummen
Positionssumme 473,00
Gesamtbetrag der Zuschläge 0,00
Rechnungssumme ohne USt. 473,00
Steuerbetrag 56,87
Bruttosumme 529,87
Erhaltene Anzahlungen 0,00
Zahlbetrag 529,87"""


def test_modern_layout_rate_before_label():
    inv = read(MODERN)
    assert inv.invoice_number == "RE-2026-0042" and str(inv.issue_date) == "2026-03-02"
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("1685.00"), D("305.15"), D("1990.15"))
    assert inv.supplier_vat_id == "DE136695976" and inv.supplier_iban == "DE02120300000000202051"
    assert Reason.MATH_GROSS not in {i.code for i in check_invoice(inv)}


def test_visualiser_layout_date_before_number_and_table_tax_rows():
    inv = read(VISUALISER)
    assert inv.invoice_number == "471102" and str(inv.issue_date) == "2018-03-05"
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("473.00"), D("56.87"), D("529.87"))
    assert inv.supplier_vat_id == "DE136695976"


def test_zero_total_lines_are_never_taken_as_totals():
    inv = read(VISUALISER)
    assert inv.total_gross != 0 and inv.total_net != 0          # "Gesamtbetrag der Zuschläge 0,00" is excluded


def test_kerning_gaps_in_labels():                                # pypdf splits words: "Br uttosumme", "Zahlbetr ag"
    inv = read("Muster GmbH\nRechnung Nr. R-1\nRechnungssumme ohne USt. 198,00\nSteuerbetrag 37,62\nBr uttosumme 235,62\nZahlbetr ag 235,62")
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("198.00"), D("37.62"), D("235.62"))


def test_table_header_row_does_not_leak_the_next_row():
    inv = read("Muster GmbH\nRechnung Nr. R-2\nAmount Product VAT Price Total\n1.00 Widget 19 % 5.00 5.00\n"
               "Net total: 100.00 €\nVAT total: 19.00 €\nGesamtbetrag: 119.00 €")
    assert inv.total_gross == D("119.00")


def test_french_labels():
    inv = read("Facture FA-2017-0010\nDate de facture 13/11/2017\nTotal HT 624,90 €\nTotal taxes 46,25 €\nTotal TTC 671,15 €")
    assert inv.invoice_number == "FA-2017-0010" and str(inv.issue_date) == "2017-11-13"
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("624.90"), D("46.25"), D("671.15"))


def test_kleinunternehmer_net_equals_gross():
    inv = read("Anna Beispiel\nRechnung Nr. K-7\nDatum 01.12.2026\nNettosumme 350,00 €\nBruttosumme 350,00 €\n"
               "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet.")
    assert inv.is_kleinunternehmer and (inv.total_net, inv.total_tax, inv.total_gross) == (D("350.00"), D("0"), D("350.00"))


def test_dates_are_not_mistaken_for_amounts():
    inv = read("Muster GmbH\nRechnung Nr. R-3\nDatum 20.08.2026\nLeistungszeitraum 03.08.2026 – 07.08.2026\n"
               "Nettosumme 100,00 €\nUmsatzsteuer 19,00 €\nBruttosumme 119,00 €")
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("100.00"), D("19.00"), D("119.00"))


def test_inconsistent_amounts_lower_confidence_and_never_auto_approve(inbox):
    text = ["Muster GmbH", "Rechnung Nr. R-4", "Datum 01.12.2026", "Nettosumme 100,00 €", "Umsatzsteuer 19,00 €", "Bruttosumme 500,00 €",
            "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976"]
    make_text_pdf(inbox / "x.pdf", text)
    ex = parse_invoice_text("\n".join(text))
    assert ex.confidence <= 0.6
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"))[0]
    assert d.status is Status.NEEDS_REVIEW and Reason.MATH_GROSS in {i.code for i in d.issues}


def test_review_list_shows_what_was_read(tmp_path, capsys):
    inbox = tmp_path / "in"; inbox.mkdir()
    make_text_pdf(inbox / "r.pdf", ["Musterbau GmbH", "Rechnung Nr. RE-9", "Datum 02.03.2026", "Nettosumme 100,00 €",
                                    "Umsatzsteuer 19,00 €", "Bruttosumme 119,00 €"])
    main(["run", "--inbox", str(inbox), "--out", str(tmp_path / "o")])
    capsys.readouterr()
    main(["review", "list", "--db", str(tmp_path / "o" / "reviews.db")])
    out = capsys.readouterr().out
    assert "read as:" in out and "RE-9" in out and "net 100.00 + tax 19.00 = gross 119.00" in out


# --- policy: invoices read from visible text are never auto-approved unless explicitly allowed -------------------------
GOOD = ["Musterbau GmbH", "Rechnung Nr. RE-9", "Datum 02.03.2026", "Nettosumme 100,00 €", "Umsatzsteuer 19,00 €",
        "Bruttosumme 119,00 €", "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976"]


def test_text_read_invoice_needs_confirmation_by_default(inbox):
    make_text_pdf(inbox / "r.pdf", GOOD)
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"))[0]
    assert d.status is Status.NEEDS_REVIEW
    assert [i.code for i in d.issues] == [Reason.TEXT_READING_UNVERIFIED]       # everything else was fine


def test_opt_in_allows_auto_approval_of_text_read_invoice(inbox):
    make_text_pdf(inbox / "r.pdf", GOOD)
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"), auto_approve_text=True)[0]
    assert d.status is Status.AUTO_APPROVED and d.issues == []


def test_cli_flag_enables_text_auto_approval(tmp_path):
    inbox = tmp_path / "in"; inbox.mkdir(); make_text_pdf(inbox / "r.pdf", GOOD)
    main(["run", "--inbox", str(inbox), "--out", str(tmp_path / "a")])
    assert not list((tmp_path / "a").glob("approved_*.csv"))
    main(["run", "--inbox", str(inbox), "--out", str(tmp_path / "b"), "--auto-approve-text"])
    assert list((tmp_path / "b").glob("approved_*.csv"))


def test_structured_xml_is_unaffected_by_the_text_policy(inbox):
    from docpipe.samples import cii_xml
    (inbox / "x.xml").write_text(cii_xml(dn_ref=None, lines=[("", "D", "1", "10.00", "19")]), encoding="utf-8")
    assert process_batch(collect_files(inbox), ReviewStore(":memory:"))[0].status is Status.AUTO_APPROVED
