"""English / US-style invoices (USD, no VAT, month-name dates, values listed before labels): lessons from the Superstore samples."""
from datetime import date
from decimal import Decimal as D

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from docpipe.extract.textparse import _named_dates, parse_invoice_text
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.review_queue import ReviewStore


def read(t):
    return parse_invoice_text(t).invoice


# the same page as the file stores it: all values first, labels afterwards (what a column-wise PDF text dump looks like)
PLAIN_ORDER = """INVOICE
# 36651
SuperStore
Bill To:
Aaron Hawkins
May 12 2012
$1,353.08
Date:
Balance Due:
Item Quantity Rate Amount
Iceberg Nesting Folding Chair 6 $279.46 $1,676.74
$1,676.74
$335.35
$11.69
$1,353.08
Subtotal:
Discount (20%):
Shipping:
Total:"""

# the same page in visual order: label and value on one row
VISUAL_ORDER = """SuperStore
                                 INVOICE
                                 # 36651
Date:            May 12 2012
Balance Due:     $1,353.08
Item          Quantity      Rate        Amount
Iceberg Nesting Folding Chair   6   $279.46   $1,676.74
Subtotal:          $1,676.74
Discount (20%) :   $335.35
Shipping:          $11.69
Total:             $1,353.08"""


@pytest.mark.parametrize("text,expected", [
    ("May 12 2012", date(2012, 5, 12)), ("Jun 5, 2023", date(2023, 6, 5)), ("12 May 2012", date(2012, 5, 12)),
    ("5. Juni 2023", date(2023, 6, 5)), ("3. Mai 2026", date(2026, 5, 3)), ("Oct 24 2012", date(2012, 10, 24)),
    ("1. März 2026", date(2026, 3, 1)), ("21st Apr 2012", date(2012, 4, 21)),
])
def test_month_name_dates(text, expected):
    assert _named_dates(text) == [expected]


def test_visual_order_reading_adds_up():
    inv = read(VISUAL_ORDER)
    assert (inv.total_net, inv.total_tax, inv.total_gross) == (D("1353.08"), D("0"), D("1353.08"))
    assert inv.invoice_number == "36651" and inv.issue_date == date(2012, 5, 12)
    assert inv.supplier_name == "SuperStore" and inv.currency == "USD"


def test_subtotal_is_never_the_gross_total():
    inv = read(VISUAL_ORDER)
    assert inv.total_gross != D("1676.74")


def test_net_total_and_subtotal_lines_are_not_gross():
    inv = read("Muster GmbH\nRechnung Nr. R-1\nNet total: 100.00 €\nSubtotal 100.00 €\nVAT total: 19.00 €\nTotal: 119.00 €")
    assert inv.total_gross == D("119.00")


def test_dollar_and_euro_currency_detection():
    assert read("Rechnung Nr. R-1\nTotal $10.00").currency == "USD"
    assert read("Rechnung Nr. R-1\nGesamtbetrag 10,00 €").currency == "EUR"


@pytest.mark.parametrize("text,expected", [
    ("INVOICE\n# 1\nSuperStore\nBill To:", "SuperStore"),
    ("Rechnung\nMusterbau GmbH\nMusterstraße 1", "Musterbau GmbH"),
    ("INVOICE\nJun 5, 2023\n$0.00\nTotal: $0.00", None),
])
def test_supplier_name_heuristic(text, expected):
    assert read(text).supplier_name == expected


def _column_pdf(path, values_first: bool):
    """Labels at the left, values at the right, but written to the file in the order you choose."""
    c = canvas.Canvas(str(path), pagesize=A4)
    c.drawString(50, 800, "SuperStore"); c.drawString(400, 800, "INVOICE"); c.drawString(400, 782, "# 777")
    c.drawString(350, 740, "Date:"); c.drawString(450, 740, "May 12 2012")
    rows = [("Subtotal:", "$100.00"), ("Shipping:", "$5.00"), ("Total:", "$105.00")]
    y = 600
    if values_first:
        for _, v in rows:
            c.drawString(450, y, v); y -= 20
        y = 600
        for l, _ in rows:
            c.drawString(350, y, l); y -= 20
    else:
        for l, v in rows:
            c.drawString(350, y, l); c.drawString(450, y, v); y -= 20
    c.save()


@pytest.mark.parametrize("values_first", [False, True])
def test_pdf_with_values_before_labels(inbox, values_first):
    _column_pdf(inbox / "us.pdf", values_first)
    d = process_batch(collect_files(inbox), ReviewStore(":memory:"), require_delivery_note=False)[0]
    inv = d.extraction.invoice
    assert inv.total_gross == D("105.00") and inv.invoice_number == "777" and inv.issue_date == date(2012, 5, 12)
    assert inv.currency == "USD" and d.status is Status.NEEDS_REVIEW                  # USD, no VAT: never auto-approved
    assert Reason.NON_EUR_CURRENCY in {i.code for i in d.issues}


def test_zero_total_invoice_is_flagged():
    inv = read("INVOICE\nBill To:\nJun 5, 2023\n$0.00\nDate:\nBalance Due:\nTotal: $0.00")
    from docpipe.validate import check_invoice
    assert Reason.ZERO_TOTAL in {i.code for i in check_invoice(inv)}
