"""End-to-end tests for the local HTTP web interface (docpipe serve)."""
import json
import re
import threading
import urllib.error
import urllib.request

from docpipe.samples import cii_xml
from docpipe.web import INDEX_HTML, make_server
from conftest import make_text_pdf


def _req(base: str, path: str, method: str = "GET", body=None, headers=None):
    hdrs = dict(headers or {})
    data = body
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as err:
        return err.code, err.read(), dict(err.headers)


def test_index_html_js_has_no_broken_quote_escapes():
    m = re.search(r"<script>(.*?)</script>", INDEX_HTML, re.S)
    assert m is not None
    script = m.group(1)
    assert '""":"&quot;"' not in script
    assert r'\"' not in script
    assert "refreshAll()" in script
    assert "function esc(" in script


def test_web_full_workflow_upload_run_filter_paginate_bulk_and_security(tmp_path):
    inbox, out = tmp_path / "inbox", tmp_path / "out"
    srv = make_server(inbox=inbox, out=out, host="127.0.0.1", port=0, check_ollama=False)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        code, body, _ = _req(base, "/")
        assert code == 200 and b"RechnungsCheck" in body and b"100% Local" in body

        code, body, _ = _req(base, "/api/status")
        st = json.loads(body)
        assert code == 200 and st["pending"] == 0 and st["inbox_files"] == 0

        xml_bytes = cii_xml(number="RE-WEB-1", dn_ref=None, lines=[("", "Service", "1", "100.00", "19")]).encode()
        code, body, _ = _req(base, "/api/upload", "POST", body=xml_bytes, headers={"X-Filename": "inv1.xml"})
        assert code == 200 and json.loads(body)["filename"] == "inv1.xml"

        code, body, _ = _req(base, "/api/upload", "POST", body=xml_bytes, headers={"X-Filename": "inv1.xml"})
        assert code == 200 and json.loads(body)["already_existed"] is True

        xml2_bytes = cii_xml(number="RE-WEB-2", dn_ref=None, lines=[("", "Service", "2", "100.00", "19")]).encode()
        code, body, _ = _req(base, "/api/upload", "POST", body=xml2_bytes, headers={"X-Filename": "inv1.xml"})
        assert code == 200 and json.loads(body)["filename"] == "inv1_1.xml"

        pdf_tmp = tmp_path / "plain.pdf"
        make_text_pdf(pdf_tmp, [
            "Nordlicht GmbH", "Rechnungsnummer: RE-PDF-1", "Rechnungsdatum: 01.12.2026",
            "Nettobetrag: 100,00 EUR", "MwSt. 19%: 19,00 EUR", "Gesamtbetrag: 119,00 EUR",
            "IBAN: DE89 3704 0044 0532 0130 00", "USt-IdNr.: DE136695976",
        ])
        code, _, _ = _req(base, "/api/upload", "POST", body=pdf_tmp.read_bytes(), headers={"X-Filename": "plain.pdf"})
        assert code == 200

        code, _, _ = _req(base, "/api/upload", "POST", body=b"hi", headers={"X-Filename": "script.exe"})
        assert code == 400

        code, body, _ = _req(base, "/api/run", "POST", body={"require_delivery_note": False})
        res = json.loads(body)
        assert code == 200 and res["approved"] == 2 and res["needs_review"] == 1 and res["rejected"] == 0

        code, body, _ = _req(base, "/api/queue?clean=1")
        q = json.loads(body)
        assert code == 200 and q["total"] == 1 and q["items"][0]["is_clean"] is True
        assert q["items"][0]["summary"]["invoice_number"] == "RE-PDF-1"

        code, body, _ = _req(base, "/api/review/export", "POST")
        exp = json.loads(body)
        assert code == 200 and exp["count"] == 1
        code, csv_bytes, _ = _req(base, exp["url"])
        assert code == 200 and b"RE-PDF-1" in csv_bytes

        code, body, _ = _req(base, "/api/review/approve-clean", "POST")
        bulk = json.loads(body)
        assert code == 200 and bulk["approved_count"] == 1 and bulk["exported"]

        code, body, _ = _req(base, "/api/demo", "POST")
        demo = json.loads(body)
        assert code == 200 and demo["needs_review"] >= 1 and demo["rejected"] >= 1

        code, body, _ = _req(base, "/api/queue?issue=QTY_OVERBILLED")
        q_over = json.loads(body)
        assert code == 200 and q_over["total"] == 1 and q_over["items"][0]["source"] == "04_overbilled.xml"

        over_id = q_over["items"][0]["id"]
        code, body, _ = _req(base, f"/api/review/{over_id}/resolve", "POST",
                             body={"resolution": "approved", "note": "ok with supplier"})
        assert code == 200 and json.loads(body)["exported"]

        code, body, _ = _req(base, "/api/queue?status=rejected&page=1&page_size=1")
        qp = json.loads(body)
        assert code == 200 and qp["total"] == 3 and qp["pages"] == 3 and len(qp["items"]) == 1

        before_inbox = sorted(p.name for p in inbox.iterdir())
        code, body, _ = _req(base, "/api/review/reject-filtered", "POST",
                             body={"status": "rejected", "note": "confirmed bad docs"})
        assert code == 200 and json.loads(body)["rejected_count"] == 3
        assert sorted(p.name for p in inbox.iterdir()) == before_inbox

        code, body, _ = _req(base, "/api/queue")
        assert code == 200 and json.loads(body)["total"] == 0

        code, body, _ = _req(base, "/api/processed?q=RE-WEB-1")
        proc = json.loads(body)
        assert code == 200 and len(proc) == 1 and proc[0]["invoice_number"] == "RE-WEB-1"

        code, _, _ = _req(base, "/api/file/..%2F..%2Fetc%2Fpasswd")
        assert code == 404
        code, _, _ = _req(base, "/api/export/reviews.db")
        assert code == 404
    finally:
        srv.shutdown()
        srv.server_close()
