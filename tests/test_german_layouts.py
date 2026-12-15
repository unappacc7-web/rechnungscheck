"""10 realistic German B2B invoice PDF layouts rendered with ReportLab and verified against exact ground truth."""
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from docpipe.extract import _best_text_reading
from docpipe.extract.textparse import parse_invoice_text
from docpipe.ingest import load_document
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.review_queue import ReviewStore


def _render(path: Path, draw_fn) -> Path:
    c = canvas.Canvas(str(path), pagesize=A4)
    draw_fn(c)
    c.save()
    return path


def _l1_din5008(c):
    c.setFont("Helvetica-Bold", 14); c.drawString(50, 800, "Nordlicht Technik GmbH")
    c.setFont("Helvetica", 9); c.drawString(50, 785, "Hafenstraße 42, 20457 Hamburg")
    c.drawString(50, 720, "Kunde: Musterbau AG, Industriestr. 10, 21073 Hamburg")
    c.setFont("Helvetica-Bold", 12); c.drawString(50, 660, "RECHNUNG")
    c.setFont("Helvetica", 10)
    c.drawString(360, 700, "Rechnungsnummer: RE-2026-1042")
    c.drawString(360, 685, "Rechnungsdatum: 14.11.2026")
    c.drawString(360, 670, "Fällig am: 28.11.2026")
    c.drawString(50, 590, "1     Industriesensor S-400         5 Stk.   120,00 EUR     600,00 EUR")
    c.drawString(50, 575, "2     Montagesatz M-12              2 Stk.    45,00 EUR      90,00 EUR")
    c.drawString(330, 520, "Nettobetrag:          690,00 €")
    c.drawString(330, 505, "zzgl. 19% MwSt.:      131,10 €")
    c.setFont("Helvetica-Bold", 10); c.drawString(330, 485, "Rechnungsbetrag:      821,10 €")
    c.setFont("Helvetica", 8)
    c.drawString(50, 60, "Bankverbindung: IBAN DE89 3704 0044 0532 0130 00 | USt-IdNr.: DE136695976")


def _l2_mixed_vat(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Alster Büro & Catering KG")
    c.setFont("Helvetica", 10)
    c.drawString(50, 750, "Rechnung Nr. ABC-2026-88")
    c.drawString(50, 735, "Datum: 20.11.2026")
    c.drawString(300, 600, "Summe Netto:              500,00 €")
    c.drawString(300, 585, "Umsatzsteuer 19% auf 400,00: 76,00 €")
    c.drawString(300, 570, "Umsatzsteuer 7% auf 100,00:   7,00 €")
    c.drawString(300, 550, "Gesamtbetrag Brutto:      583,00 €")
    c.drawString(50, 60, "USt-IdNr.: DE136695976  IBAN: DE89370400440532013000")


def _l3_kleinunternehmer_single_total(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Werkstatt Max Weber")
    c.setFont("Helvetica", 10)
    c.drawString(50, 760, "Rechnungs-Nr.: 2026/051")
    c.drawString(50, 745, "Rechnungsdatum: 02.12.2026")
    c.drawString(50, 690, "Reparatur Schaltschrank pauschal    350,00 EUR")
    c.drawString(300, 620, "Gesamtbetrag: 350,00 EUR")
    c.drawString(50, 560, "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet.")
    c.drawString(50, 60, "Steuernummer: 181/815/08155 | IBAN: DE89 3704 0044 0532 0130 00")


def _l4_horizontal_table(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Elbe Logistik GmbH")
    c.setFont("Helvetica", 10)
    c.drawString(50, 760, "Rechnungsnummer: EL-90041")
    c.drawString(50, 745, "Belegdatum: 18.11.2026")
    c.drawString(50, 680, "Palettenversand Hamburg - München   1.200,00 EUR")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(60, 580, "Nettobetrag"); c.drawString(220, 580, "MwSt. 19%"); c.drawString(380, 580, "Bruttobetrag")
    c.setFont("Helvetica", 10)
    c.drawString(60, 562, "1.200,00 EUR"); c.drawString(220, 562, "228,00 EUR"); c.drawString(380, 562, "1.428,00 EUR")
    c.drawString(50, 60, "USt-IdNr.: DE136695976 | IBAN: DE89 3704 0044 0532 0130 00")


def _l5_buyer_vat_first(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Hanseatische IT-Systeme GmbH")
    c.setFont("Helvetica", 10)
    c.drawString(50, 740, "Kunde: Beispiel GmbH")
    c.drawString(50, 725, "Ihre USt-IdNr.: DE999999999")
    c.drawString(350, 740, "Rechnungsnummer: HIT-2026-309")
    c.drawString(350, 725, "Datum: 01.12.2026")
    c.drawString(300, 600, "Netto: 2.000,00 €")
    c.drawString(300, 585, "MwSt. 19%: 380,00 €")
    c.drawString(300, 565, "Brutto: 2.380,00 €")
    c.drawString(50, 60, "Unsere USt-IdNr.: DE136695976 | IBAN: DE89 3704 0044 0532 0130 00")


def _l6_multipage_uebertrag(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Stahlbau Nord GmbH")
    c.setFont("Helvetica", 10)
    c.drawString(50, 760, "Rechnung Nr. SN-2026-77")
    c.drawString(50, 745, "Rechnungsdatum: 10.11.2026")
    c.drawString(300, 120, "Übertrag / Zwischensumme: 1.000,00 €")
    c.showPage()
    c.setFont("Helvetica", 10)
    c.drawString(50, 780, "Seite 2 - Übertrag: 1.000,00 €")
    c.drawString(300, 620, "Gesamtbetrag Netto:  1.500,00 €")
    c.drawString(300, 605, "zzgl. 19% USt.:        285,00 €")
    c.drawString(300, 585, "Rechnungsbetrag:     1.785,00 €")
    c.drawString(50, 60, "USt-IdNr.: DE136695976 | IBAN: DE89 3704 0044 0532 0130 00")


def _l7_shipping_discount(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Bürobedarf Schmidt GmbH")
    c.setFont("Helvetica", 10)
    c.drawString(50, 760, "Rechnungs-Nr.: BS-4410")
    c.drawString(50, 745, "Datum: 25.11.2026")
    c.drawString(300, 650, "Warenwert:            500,00 €")
    c.drawString(300, 635, "Rabatt 10%:           -50,00 €")
    c.drawString(300, 620, "Versandkosten:         15,00 €")
    c.drawString(300, 600, "Nettobetrag:          465,00 €")
    c.drawString(300, 585, "MwSt. 19%:             88,35 €")
    c.drawString(300, 565, "Zu zahlen:            553,35 €")
    c.drawString(50, 60, "USt-IdNr.: DE136695976 | IBAN: DE89 3704 0044 0532 0130 00")


def _l8_reverse_charge(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "AlpenCloud Solutions GmbH")
    c.setFont("Helvetica", 10)
    c.drawString(50, 760, "Rechnung Nr. AC-2026-19")
    c.drawString(50, 745, "Rechnungsdatum: 05.12.2026")
    c.drawString(300, 620, "Nettobetrag:          950,00 €")
    c.drawString(300, 605, "USt. 0%:                0,00 €")
    c.drawString(300, 585, "Rechnungsbetrag:      950,00 €")
    c.drawString(50, 540, "Steuerschuldnerschaft des Leistungsempfängers (§ 13b UStG / Reverse Charge).")
    c.drawString(50, 60, "USt-IdNr.: ATU13585627 | IBAN: AT61 1904 3002 3457 3201")


def _l9_credit_note(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Nordlicht Technik GmbH")
    c.setFont("Helvetica-Bold", 12); c.drawString(50, 760, "GUTSCHRIFT / RECHNUNGSKORREKTUR")
    c.setFont("Helvetica", 10)
    c.drawString(50, 735, "Belegnummer: GS-2026-09")
    c.drawString(50, 720, "Datum: 06.12.2026")
    c.drawString(300, 620, "Nettobetrag:          100,00 €")
    c.drawString(300, 605, "MwSt. 19%:             19,00 €")
    c.drawString(300, 585, "Gesamtbetrag:         119,00 €")
    c.drawString(50, 60, "USt-IdNr.: DE136695976 | IBAN: DE89 3704 0044 0532 0130 00")


def _l10_handwerker(c):
    c.setFont("Helvetica-Bold", 13); c.drawString(50, 800, "Elektro Meier Meisterbetrieb")
    c.setFont("Helvetica", 10)
    c.drawString(360, 800, "Rechnung Nr.: EM-2026-12")
    c.drawString(360, 785, "vom 03.12.2026")
    c.drawString(300, 600, "Summe Netto:          520,00 €")
    c.drawString(300, 585, "zzgl. 19 % MwSt.:      98,80 €")
    c.drawString(300, 565, "Endbetrag:            618,80 €")
    c.drawString(50, 60, "Steuernummer: 181/815/08155 | IBAN: DE89 3704 0044 0532 0130 00")


CASES = [
    ("din5008", _l1_din5008, dict(num="RE-2026-1042", dt=date(2026, 11, 14), net=D("690.00"), tax=D("131.10"), gross=D("821.10"), vat="DE136695976")),
    ("mixed_vat", _l2_mixed_vat, dict(num="ABC-2026-88", dt=date(2026, 11, 20), net=D("500.00"), tax=D("83.00"), gross=D("583.00"), vat="DE136695976")),
    ("kleinunternehmer", _l3_kleinunternehmer_single_total, dict(num="2026/051", dt=date(2026, 12, 2), net=D("350.00"), tax=D("0"), gross=D("350.00"), klein=True, taxno="181/815/08155")),
    ("horizontal_table", _l4_horizontal_table, dict(num="EL-90041", dt=date(2026, 11, 18), net=D("1200.00"), tax=D("228.00"), gross=D("1428.00"), vat="DE136695976")),
    ("buyer_vat_first", _l5_buyer_vat_first, dict(num="HIT-2026-309", dt=date(2026, 12, 1), net=D("2000.00"), tax=D("380.00"), gross=D("2380.00"), vat="DE136695976")),
    ("multipage_uebertrag", _l6_multipage_uebertrag, dict(num="SN-2026-77", dt=date(2026, 11, 10), net=D("1500.00"), tax=D("285.00"), gross=D("1785.00"), vat="DE136695976")),
    ("shipping_discount", _l7_shipping_discount, dict(num="BS-4410", dt=date(2026, 11, 25), net=D("465.00"), tax=D("88.35"), gross=D("553.35"), vat="DE136695976")),
    ("reverse_charge", _l8_reverse_charge, dict(num="AC-2026-19", dt=date(2026, 12, 5), net=D("950.00"), tax=D("0.00"), gross=D("950.00"), vat="ATU13585627")),
    ("credit_note", _l9_credit_note, dict(num="GS-2026-09", dt=date(2026, 12, 6), net=D("100.00"), tax=D("19.00"), gross=D("119.00"), vat="DE136695976", credit=True)),
    ("handwerker", _l10_handwerker, dict(num="EM-2026-12", dt=date(2026, 12, 3), net=D("520.00"), tax=D("98.80"), gross=D("618.80"), taxno="181/815/08155")),
]


@pytest.mark.parametrize("name,draw_fn,exp", CASES, ids=[c[0] for c in CASES])
def test_german_invoice_layout(tmp_path, name, draw_fn, exp):
    pdf = _render(tmp_path / f"{name}.pdf", draw_fn)
    ex = _best_text_reading(load_document(pdf))
    inv = ex.invoice
    assert ex.confidence >= 0.85
    assert inv.invoice_number == exp["num"]
    assert inv.issue_date == exp["dt"]
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (exp["net"], exp["tax"], exp["gross"])
    if "vat" in exp:
        assert inv.supplier_vat_id == exp["vat"]
    if "taxno" in exp:
        assert inv.supplier_tax_number == exp["taxno"]
    if exp.get("klein"):
        assert inv.is_kleinunternehmer
    if exp.get("credit"):
        assert inv.is_credit_note


def test_credit_note_pdf_never_auto_approves_even_with_auto_approve_text(inbox):
    _render(inbox / "gs.pdf", _l9_credit_note)
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"), auto_approve_text=True)[0]
    assert d.status is Status.NEEDS_REVIEW
    assert Reason.CREDIT_NOTE in {i.code for i in d.issues}


def test_only_buyer_vat_id_is_not_attributed_to_supplier():
    t = ("Muster GmbH\nKunde: Käufer AG\nIhre USt-IdNr.: DE999999999\nRechnungsnummer: R-1\n"
         "Datum: 01.12.2026\nNetto: 100,00 €\nMwSt. 19%: 19,00 €\nBrutto: 119,00 €")
    assert parse_invoice_text(t).invoice.supplier_vat_id is None


def test_prose_mentioning_sepa_gutschrift_is_not_a_credit_note():
    t = ("Muster GmbH\nRechnung Nr. R-10\nDatum: 01.12.2026\nNetto: 100,00 €\nMwSt. 19%: 19,00 €\n"
         "Brutto: 119,00 €\nHinweis: Zahlung per SEPA-Gutschrift oder Überweisung.")
    assert not parse_invoice_text(t).invoice.is_credit_note
