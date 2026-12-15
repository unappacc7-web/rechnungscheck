import csv

from docpipe.cli import main
from docpipe.review_queue import ReviewStore
from conftest import make_text_pdf

GOOD = ["Musterbau GmbH", "Rechnung Nr. {n}", "Datum 02.03.2026", "Nettosumme 100,00 €", "Umsatzsteuer 19,00 €",
        "Bruttosumme 119,00 €", "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976"]


def setup(tmp_path):
    inbox = tmp_path / "in"; inbox.mkdir()
    for n in ("RE-1", "RE-2", "RE-3"):                                      # clean: only "please confirm" is open
        make_text_pdf(inbox / f"{n}.pdf", [l.format(n=n) for l in GOOD])
    make_text_pdf(inbox / "odd.pdf", ["Muster GmbH", "Rechnung Nr. X-9", "Nettosumme 100,00 €"])   # real problems too
    out = tmp_path / "out"
    main(["run", "--inbox", str(inbox), "--out", str(out)])
    return out, out / "reviews.db"


def test_export_writes_one_row_per_open_item(tmp_path, capsys):
    out, db = setup(tmp_path)
    assert main(["review", "export", "--db", str(db), "--out", str(out)]) == 0
    files = list(out.glob("review_queue_*.csv"))
    assert len(files) == 1
    rows = list(csv.DictReader(open(files[0], encoding="utf-8-sig"), delimiter=";"))
    assert len(rows) == 4 and {r["invoice_number"] for r in rows} == {"RE-1", "RE-2", "RE-3", "X-9"}
    row = next(r for r in rows if r["invoice_number"] == "RE-1")
    assert row["gross"] == "119.00" and row["issues"] == "TEXT_READING_UNVERIFIED"


def test_approve_clean_only_touches_items_with_nothing_else_open(tmp_path, capsys):
    out, db = setup(tmp_path)
    capsys.readouterr()
    assert main(["review", "approve-clean", "--db", str(db), "--out", str(out), "--yes"]) == 0
    assert "Approved 3 items" in capsys.readouterr().out
    left = ReviewStore(db).pending()
    assert len(left) == 1 and "odd" in left[0]["source"]                      # the one with real problems stays open
    bulk = list(out.glob("approved_*_bulk.csv"))
    assert len(bulk) == 1
    text = bulk[0].read_text(encoding="utf-8-sig")
    assert text.count("manual") == 3 and "X-9" not in text


def test_approve_clean_asks_for_confirmation(tmp_path, monkeypatch, capsys):
    out, db = setup(tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_: "no")
    assert main(["review", "approve-clean", "--db", str(db), "--out", str(out)]) == 1
    assert len(ReviewStore(db).pending()) == 4                                  # nothing changed
    monkeypatch.setattr("builtins.input", lambda *_: "yes")
    assert main(["review", "approve-clean", "--db", str(db), "--out", str(out)]) == 0
    assert len(ReviewStore(db).pending()) == 1


def test_approve_clean_with_nothing_to_do(tmp_path, capsys):
    inbox = tmp_path / "in"; inbox.mkdir()
    make_text_pdf(inbox / "odd.pdf", ["Muster GmbH", "Rechnung Nr. X-9", "Nettosumme 100,00 €"])
    main(["run", "--inbox", str(inbox), "--out", str(tmp_path / "o")])
    capsys.readouterr()
    assert main(["review", "approve-clean", "--db", str(tmp_path / "o" / "reviews.db"), "--out", str(tmp_path / "o"), "--yes"]) == 0
    assert "0 open items" in capsys.readouterr().out


def test_export_neutralises_spreadsheet_formulas(tmp_path):
    inbox = tmp_path / "in"; inbox.mkdir()
    make_text_pdf(inbox / "f.pdf", ["=HYPERLINK(1)", "Rechnung Nr. R-1", "Nettosumme 100,00 €"])
    main(["run", "--inbox", str(inbox), "--out", str(tmp_path / "o")])
    main(["review", "export", "--db", str(tmp_path / "o" / "reviews.db"), "--out", str(tmp_path / "o")])
    text = next((tmp_path / "o").glob("review_queue_*.csv")).read_text(encoding="utf-8-sig")
    assert "'=HYPERLINK" in text and ";=HYPERLINK" not in text
