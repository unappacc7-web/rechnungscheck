from pathlib import Path

from docpipe.cli import main
from docpipe.samples import write_demo_inbox


def test_cli_run_review_and_rerun_never_overwrites(tmp_path, capsys):
    inbox, out = tmp_path / "inbox", tmp_path / "out"
    write_demo_inbox(inbox)
    assert main(["run", "--inbox", str(inbox), "--out", str(out)]) == 0
    first = sorted(out.glob("approved_*.csv"))
    assert len(first) == 1
    content = first[0].read_text(encoding="utf-8-sig")
    assert "RE-2026-001" in content

    capsys.readouterr()
    assert main(["run", "--inbox", str(inbox), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "0 new documents" in text and "10 skipped" in text
    assert first[0].read_text(encoding="utf-8-sig") == content        # earlier export untouched
    assert len(list(out.glob("approved_*.csv"))) == 1                 # nothing new written

    assert main(["review", "list", "--db", str(out / "reviews.db")]) == 0
    assert "QTY_OVERBILLED" in capsys.readouterr().out
    assert main(["review", "approved", "3", "--note", "ok", "--db", str(out / "reviews.db"), "--out", str(out)]) == 0
    assert main(["review", "approved", "3", "--db", str(out / "reviews.db"), "--out", str(out)]) == 1   # already resolved


def test_cli_empty_inbox(tmp_path, capsys):
    (tmp_path / "in").mkdir()
    assert main(["run", "--inbox", str(tmp_path / "in"), "--out", str(tmp_path / "o")]) == 0
    assert "No supported files" in capsys.readouterr().out


def test_no_empty_export_when_nothing_approved(tmp_path, capsys):
    inbox = tmp_path / "in"; inbox.mkdir()
    (inbox / "bad.xml").write_text("<broken", encoding="utf-8")
    assert main(["run", "--inbox", str(inbox), "--out", str(tmp_path / "o")]) == 0
    assert not list((tmp_path / "o").glob("approved_*.csv"))
    assert list((tmp_path / "o").glob("decisions_*.json"))
    assert "No invoices were approved" in capsys.readouterr().out
