import hashlib
import json
from decimal import Decimal as D

from docpipe.export import export_approved
from docpipe.export.writer import safe_cell
from docpipe.models import Reason, Status
from docpipe.pipeline import collect_files, process_batch
from docpipe.review_queue import ReviewStore
from docpipe.samples import cii_xml, delivery_note_json, write_demo_inbox
from conftest import make_pdf_with_xml, make_text_pdf


def run(inbox, store, **kw):
    return {d.source: d for d in process_batch(collect_files(inbox), store, **kw)}


def codes(d):
    return {i.code for i in d.issues}


def test_demo_inbox_outcomes(inbox, store):
    write_demo_inbox(inbox)
    r = run(inbox, store)
    assert r["01_clean_invoice.xml"].status is Status.AUTO_APPROVED
    assert r["02_math_error.xml"].status is Status.REJECTED and Reason.MATH_GROSS in codes(r["02_math_error.xml"])
    assert Reason.INVALID_IBAN in codes(r["03_bad_iban.xml"])
    assert r["04_overbilled.xml"].status is Status.NEEDS_REVIEW and Reason.QTY_OVERBILLED in codes(r["04_overbilled.xml"])
    assert r["05_kleinunternehmer_ok.xml"].status is Status.AUTO_APPROVED
    assert r["06_shipping_discount.xml"].status is Status.AUTO_APPROVED
    assert Reason.PARSE_ERROR in codes(r["07_corrupt.xml"]) and r["07_corrupt.xml"].status is Status.REJECTED
    assert r["LS-1001.json"].doc_type == "delivery_note" and r["LS-1001.json"].status is Status.AUTO_APPROVED


def test_corrupt_file_does_not_kill_batch(inbox, store):
    (inbox / "bad.xml").write_text("<x", encoding="utf-8")
    (inbox / "bad.pdf").write_bytes(b"%PDF-1.4 garbage")
    (inbox / "ok.xml").write_text(cii_xml(dn_ref=None, lines=[("", "Dienst", "1", "10.00", "19")]), encoding="utf-8")
    r = run(inbox, store)
    assert r["ok.xml"].status is Status.AUTO_APPROVED
    assert r["bad.xml"].status is Status.REJECTED and r["bad.pdf"].status is not Status.AUTO_APPROVED


def test_missing_delivery_note_goes_to_review(inbox, store):
    (inbox / "a.xml").write_text(cii_xml(), encoding="utf-8")
    d = run(inbox, store)["a.xml"]
    assert d.status is Status.NEEDS_REVIEW and Reason.NO_DELIVERY_NOTE in codes(d)


def test_delivery_note_matched_by_po_even_without_ref(inbox, store):
    (inbox / "a.xml").write_text(cii_xml(dn_ref=None), encoding="utf-8")
    (inbox / "ls.json").write_text(delivery_note_json("LS-X", po="PO-4711"), encoding="utf-8")
    assert run(inbox, store)["a.xml"].status is Status.AUTO_APPROVED


def test_sku_not_delivered_and_underbilled(inbox, store):
    (inbox / "a.xml").write_text(cii_xml(), encoding="utf-8")
    (inbox / "ls.json").write_text(delivery_note_json(lines=[("A-100", "150")]), encoding="utf-8")
    c = codes(run(inbox, store)["a.xml"])
    assert Reason.SKU_NOT_DELIVERED in c and Reason.QTY_UNDERBILLED in c


def test_duplicate_file_rejected_and_not_requeued(inbox, store):
    (inbox / "a.xml").write_text(cii_xml(dn_ref=None, lines=[("", "D", "1", "10.00", "19")]), encoding="utf-8")
    first = run(inbox, store)["a.xml"]
    again = run(inbox, store)["a.xml"]
    assert first.status is Status.AUTO_APPROVED
    assert again.status is Status.REJECTED and Reason.DUPLICATE_FILE in codes(again)
    assert store.pending() == []


def test_same_invoice_number_different_file_flagged(inbox, store):
    lines = [("", "D", "1", "10.00", "19")]
    (inbox / "a.xml").write_text(cii_xml(dn_ref=None, lines=lines), encoding="utf-8")
    (inbox / "b.xml").write_text(cii_xml(dn_ref=None, lines=[("", "D", "2", "10.00", "19")]), encoding="utf-8")
    r = run(inbox, store)
    assert r["a.xml"].status is Status.AUTO_APPROVED
    assert Reason.DUPLICATE_INVOICE in codes(r["b.xml"]) and r["b.xml"].status is Status.NEEDS_REVIEW


def test_pdf_with_embedded_xml_uses_xml(inbox, store):
    make_pdf_with_xml(inbox / "z.pdf", cii_xml(dn_ref=None, lines=[("", "D", "1", "10.00", "19")]))
    d = run(inbox, store)["z.pdf"]
    assert d.extraction.method == "cii_xml" and d.status is Status.AUTO_APPROVED


def test_pdf_text_path_high_confidence_approves(inbox, store):
    make_text_pdf(inbox / "t.pdf", [
        "Muster GmbH", "Rechnungsnummer: RE-1", "Rechnungsdatum: 01.12.2026", "Nettobetrag: 100,00 EUR",
        "MwSt. 19%: 19,00 EUR", "Gesamtbetrag: 119,00 EUR", "IBAN: DE89 3704 0044 0532 0130 00",
        "USt-IdNr.: DE136695976"])
    d = run(inbox, store, auto_approve_text=True)["t.pdf"]          # opt-in: text-read invoices need review by default
    assert d.extraction.method == "pdf_text" and d.status is Status.AUTO_APPROVED
    assert run(inbox, ReviewStore(":memory:"))["t.pdf"].status is Status.NEEDS_REVIEW   # default: a human confirms


def test_pdf_text_path_math_error_rejected(inbox, store):
    make_text_pdf(inbox / "t.pdf", [
        "Muster GmbH", "Rechnungsnummer: RE-1", "Rechnungsdatum: 01.12.2026", "Nettobetrag: 100,00 EUR",
        "MwSt. 19%: 19,00 EUR", "Gesamtbetrag: 150,00 EUR", "IBAN: DE89 3704 0044 0532 0130 00",
        "USt-IdNr.: DE136695976"])
    d = run(inbox, store)["t.pdf"]
    # regex-scraped text is never trusted enough to hard-reject: a human decides, the error stays visible
    assert d.status is Status.NEEDS_REVIEW and Reason.MATH_GROSS in codes(d)


def test_pdf_text_path_missing_fields_goes_to_review(inbox, store):
    make_text_pdf(inbox / "t.pdf", ["Rechnungsnummer: RE-1", "Gesamtbetrag: 119,00 EUR"])
    d = run(inbox, store)["t.pdf"]
    assert d.status is not Status.AUTO_APPROVED and Reason.LOW_CONFIDENCE in codes(d)


def test_pdf_without_text_or_xml_goes_to_review(inbox, store):
    from pypdf import PdfWriter
    import io
    w = PdfWriter(); w.add_blank_page(width=200, height=200)
    buf = io.BytesIO(); w.write(buf); (inbox / "scan.pdf").write_bytes(buf.getvalue())
    d = run(inbox, store)["scan.pdf"]
    assert d.status is Status.NEEDS_REVIEW and Reason.NO_TEXT_LAYER in codes(d)


def test_unsupported_and_image_go_to_review(inbox, store):
    (inbox / "x.png").write_bytes(b"\x89PNG")
    (inbox / "notes.txt").write_text("hi")
    r = run(inbox, store)  # .txt is not collected at all
    assert "notes.txt" not in r and r["x.png"].status is Status.NEEDS_REVIEW


def test_llm_fallback_never_auto_approves_and_is_revalidated(inbox, store):
    make_text_pdf(inbox / "t.pdf", ["Rechnungsnummer: RE-1", "Gesamtbetrag: 119,00 EUR"])

    def fake_llm(prompt):
        return json.dumps({"invoice_number": "RE-1", "issue_date": "2026-12-01", "supplier_iban": "DE89370400440532013000",
                           "supplier_vat_id": "DE136695976", "total_net": "100.00", "total_tax": "19.00",
                           "total_gross": "999.00"})  # model "hallucinates" a wrong gross
    d = run(inbox, store, use_llm=True, llm_caller=fake_llm)["t.pdf"]
    assert d.extraction.method == "llm"
    assert Reason.LOW_CONFIDENCE in codes(d)
    assert Reason.MATH_GROSS in codes(d)          # deterministic core catches the hallucination
    assert d.status is Status.NEEDS_REVIEW        # untrusted extraction: human decides, no auto-reject


def test_llm_correct_output_still_needs_human(inbox, store):
    make_text_pdf(inbox / "t.pdf", ["Rechnungsnummer: RE-1"])
    ok = json.dumps({"invoice_number": "RE-1", "issue_date": "2026-12-01", "supplier_iban": "DE89370400440532013000",
                     "supplier_vat_id": "DE136695976", "total_net": "100.00", "total_tax": "19.00", "total_gross": "119.00"})
    d = run(inbox, store, use_llm=True, llm_caller=lambda p: ok)["t.pdf"]
    assert d.status is Status.NEEDS_REVIEW and d.extraction.method == "llm"


def test_llm_unavailable_falls_back_cleanly(inbox, store):
    make_text_pdf(inbox / "t.pdf", ["Rechnungsnummer: RE-1"])
    def down(prompt): raise OSError("connection refused")
    d = run(inbox, store, use_llm=True, llm_caller=down)["t.pdf"]
    assert d.extraction.method == "pdf_text" and d.status is Status.NEEDS_REVIEW  # not REJECTED: our parse failed


def test_originals_are_never_modified(inbox, store):
    write_demo_inbox(inbox)
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inbox.iterdir()}
    run(inbox, store)
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inbox.iterdir()}
    assert before == after


def test_review_queue_lifecycle(inbox, store):
    write_demo_inbox(inbox)
    run(inbox, store)
    pending = store.pending()
    assert pending and all(r["status"] in {"needs_review", "rejected"} for r in pending)
    item = pending[0]["id"]
    assert store.resolve(item, "approved", "checked with supplier")
    assert not store.resolve(item, "approved")        # already resolved
    assert all(r["id"] != item for r in store.pending())


def test_export_only_approved_and_csv_safe(inbox, store, tmp_path):
    write_demo_inbox(inbox)
    decisions = process_batch(collect_files(inbox), store)
    csv_p, json_p = export_approved(decisions, tmp_path / "out")
    rows = json.loads(json_p.read_text(encoding="utf-8"))
    names = {r["source"] for r in rows}
    assert "01_clean_invoice.xml" in names and "02_math_error.xml" not in names
    assert csv_p.read_bytes().startswith(b"\xef\xbb\xbf")         # BOM for German Excel
    assert "RE-2026-001" in csv_p.read_text(encoding="utf-8-sig")
    assert rows[0]["extraction"]["invoice"]["total_gross"] == "83.30"  # Decimal kept exact as string


def test_csv_formula_injection_neutralised():
    assert safe_cell("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert safe_cell("@SUM(A1)") == "'@SUM(A1)"
    assert safe_cell("-5.00") == "-5.00"
    assert safe_cell(D("12.30")) == "12.30"


def test_delivery_note_requirement_can_be_switched_off(inbox, store):
    (inbox / "a.xml").write_text(cii_xml(), encoding="utf-8")
    d = {x.source: x for x in process_batch(collect_files(inbox), store, require_delivery_note=False)}["a.xml"]
    assert d.status is Status.AUTO_APPROVED


def test_file_name_with_invalid_utf8_does_not_crash_the_batch(inbox, store, tmp_path):
    import os
    from docpipe.export import export_approved, export_decisions
    bad = os.path.join(str(inbox).encode(), b"inv\x84oice_\xff.xml").decode("utf-8", "surrogateescape")
    with open(bad, "wb") as f:
        f.write(cii_xml(dn_ref=None, lines=[("", "D", "1", "10.00", "19")]).encode())
    ok = inbox / "ok.xml"
    ok.write_text(cii_xml(number="RE-2", dn_ref=None, lines=[("", "D", "1", "20.00", "19")]), encoding="utf-8")
    decisions = process_batch(collect_files(inbox), store)
    assert len(decisions) == 2 and all(d.status is Status.AUTO_APPROVED for d in decisions)
    assert any("\\udc" in d.source for d in decisions)                # visibly escaped ...
    assert all(d.source.encode("utf-8") for d in decisions)           # ... and always encodable (database, JSON, console)
    export_approved(decisions, tmp_path / "o"); export_decisions(decisions, tmp_path / "o")   # exports must not crash either
