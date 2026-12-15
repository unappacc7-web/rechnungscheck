"""Findings from the first runs on real-world sample PDFs."""
import logging
import subprocess
import sys
from decimal import Decimal as D

import pytest

from docpipe.extract.textparse import parse_invoice_text
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.samples import cii_xml
from docpipe.validate.consistency import amount_forms, check_visible_matches_xml
from conftest import make_hybrid_pdf

XML = cii_xml(number="RE-2026-001", dn_ref=None, lines=[("", "Dienst", "1", "70.00", "19")])   # gross 83.30


def run(inbox, store):
    return {d.source: d for d in process_batch(collect_files(inbox), store)}


# --- "BT-109" is a field label, not the number -109 --------------------------------------------------------------
def test_hyphenated_field_labels_are_not_negative_numbers():
    t = "Nettogesamtbetrag <BT-109> <BT-5>\nBruttogesamtbetrag <BT-112> <BT-5>\nRechnungsnummer: <BT-1>"
    inv = parse_invoice_text(t).invoice
    assert inv.total_net is None and inv.total_gross is None


def test_real_negative_amounts_still_parse():
    inv = parse_invoice_text("Muster GmbH\nNettobetrag: -50,00 EUR\nGesamtbetrag: -59,50 EUR").invoice
    assert inv.total_net == D("-50.00") and inv.total_gross == D("-59.50")


# --- pypdf noise must not leak to the console -----------------------------------------------------------------------------
def test_pypdf_warnings_are_silenced():
    import docpipe.ingest.files  # noqa: F401
    assert logging.getLogger("pypdf").level >= logging.ERROR


# --- hybrid PDF: visible page vs embedded XML ----------------------------------------------------------------------
def test_amount_forms_cover_common_print_styles():
    f = amount_forms(D("1990.15"))
    assert {"1990,15", "1990.15", "1.990,15", "1 990,15", "1,990.15"} <= f


def test_matching_visible_page_is_clean(inbox, store):
    make_hybrid_pdf(inbox / "ok.pdf", XML, ["Rechnung Nr. RE-2026-001", "Gesamtbetrag 83,30 EUR"])
    d = run(inbox, store)["ok.pdf"]
    assert Reason.PDF_XML_MISMATCH not in {i.code for i in d.issues} and d.status is Status.AUTO_APPROVED


def test_thousand_separator_styles_match(inbox, store):
    xml = cii_xml(number="RE-7", dn_ref=None, lines=[("", "Dienst", "1", "1000.00", "19")])   # gross 1190.00
    make_hybrid_pdf(inbox / "t.pdf", xml, ["Rechnung RE-7", "Gesamt 1.190,00 EUR"])
    assert run(inbox, store)["t.pdf"].status is Status.AUTO_APPROVED


def test_visible_total_differs_from_xml_goes_to_review(inbox, store):
    make_hybrid_pdf(inbox / "bad.pdf", XML, ["Rechnung Nr. RE-2026-001", "Gesamtbetrag 9.999,00 EUR"])
    d = run(inbox, store)["bad.pdf"]
    assert d.status is Status.NEEDS_REVIEW and Reason.PDF_XML_MISMATCH in {i.code for i in d.issues}


def test_visible_invoice_number_differs_from_xml(inbox, store):
    make_hybrid_pdf(inbox / "bad.pdf", XML, ["Rechnung Nr. RE-2099-777", "Gesamtbetrag 83,30 EUR"])
    d = run(inbox, store)["bad.pdf"]
    assert Reason.PDF_XML_MISMATCH in {i.code for i in d.issues}


def test_image_only_pdf_skips_comparison():
    from docpipe.extract import extract_xml
    inv = extract_xml(XML.encode()).invoice
    assert check_visible_matches_xml(inv, "") == [] and check_visible_matches_xml(inv, "  \n ") == []
