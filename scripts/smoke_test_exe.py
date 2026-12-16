"""Smoke-test the built standalone RechnungsCheck executable end-to-end.

Verifies inside the frozen binary:
1. `--version` prints the package version and exits 0.
2. `demo` runs CII XML, Decimal math, schwifty IBAN, stdnum DE VAT/Steuernummer, SQLite, and CSV export.
3. `run` validates an Austrian VAT ID (proves dynamic stdnum.at.uid import works in the frozen bundle).
4. `serve --no-browser` serves the web UI (`GET /`, `GET /api/status`, `POST /api/demo`).

Usage:
    python scripts/smoke_test_exe.py dist/RechnungsCheck.exe
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

AUSTRIAN_CII = """<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
  xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
  xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
<rsm:ExchangedDocument><ram:ID>AT-2026-1</ram:ID><ram:TypeCode>380</ram:TypeCode>
<ram:IssueDateTime><udt:DateTimeString format="102">20261201</udt:DateTimeString></ram:IssueDateTime></rsm:ExchangedDocument>
<rsm:SupplyChainTradeTransaction>
<ram:IncludedSupplyChainTradeLineItem>
  <ram:AssociatedDocumentLineDocument><ram:LineID>1</ram:LineID></ram:AssociatedDocumentLineDocument>
  <ram:SpecifiedTradeProduct><ram:Name>Beratung</ram:Name></ram:SpecifiedTradeProduct>
  <ram:SpecifiedLineTradeAgreement><ram:NetPriceProductTradePrice><ram:ChargeAmount>100.00</ram:ChargeAmount></ram:NetPriceProductTradePrice></ram:SpecifiedLineTradeAgreement>
  <ram:SpecifiedLineTradeDelivery><ram:BilledQuantity unitCode="C62">1</ram:BilledQuantity></ram:SpecifiedLineTradeDelivery>
  <ram:SpecifiedLineTradeSettlement>
    <ram:ApplicableTradeTax><ram:TypeCode>VAT</ram:TypeCode><ram:CategoryCode>AE</ram:CategoryCode><ram:RateApplicablePercent>0</ram:RateApplicablePercent></ram:ApplicableTradeTax>
    <ram:SpecifiedTradeSettlementLineMonetarySummation><ram:LineTotalAmount>100.00</ram:LineTotalAmount></ram:SpecifiedTradeSettlementLineMonetarySummation>
  </ram:SpecifiedLineTradeSettlement>
</ram:IncludedSupplyChainTradeLineItem>
<ram:ApplicableHeaderTradeAgreement>
  <ram:SellerTradeParty><ram:Name>Alpen GmbH</ram:Name>
    <ram:SpecifiedTaxRegistration><ram:ID schemeID="VA">ATU13585627</ram:ID></ram:SpecifiedTaxRegistration>
  </ram:SellerTradeParty>
  <ram:BuyerTradeParty><ram:Name>Kunde AG</ram:Name></ram:BuyerTradeParty>
</ram:ApplicableHeaderTradeAgreement>
<ram:ApplicableHeaderTradeDelivery/>
<ram:ApplicableHeaderTradeSettlement>
  <ram:InvoiceCurrencyCode>EUR</ram:InvoiceCurrencyCode>
  <ram:SpecifiedTradeSettlementPaymentMeans><ram:TypeCode>58</ram:TypeCode>
    <ram:PayeePartyCreditorFinancialAccount><ram:IBANID>AT611904300234573201</ram:IBANID></ram:PayeePartyCreditorFinancialAccount>
  </ram:SpecifiedTradeSettlementPaymentMeans>
  <ram:ApplicableTradeTax><ram:CalculatedAmount>0.00</ram:CalculatedAmount><ram:TypeCode>VAT</ram:TypeCode>
    <ram:ExemptionReason>Reverse Charge</ram:ExemptionReason><ram:BasisAmount>100.00</ram:BasisAmount>
    <ram:CategoryCode>AE</ram:CategoryCode><ram:RateApplicablePercent>0</ram:RateApplicablePercent>
  </ram:ApplicableTradeTax>
  <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    <ram:LineTotalAmount>100.00</ram:LineTotalAmount><ram:TaxBasisTotalAmount>100.00</ram:TaxBasisTotalAmount>
    <ram:TaxTotalAmount currencyID="EUR">0.00</ram:TaxTotalAmount><ram:GrandTotalAmount>100.00</ram:GrandTotalAmount>
    <ram:DuePayableAmount>100.00</ram:DuePayableAmount>
  </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
</ram:ApplicableHeaderTradeSettlement>
</rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>"""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python scripts/smoke_test_exe.py <path-to-exe>")
        return 2
    exe = Path(sys.argv[1]).resolve()
    assert exe.is_file(), f"Executable not found: {exe}"

    # 1. --version
    r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60)
    print("[1] --version:", r.returncode, r.stdout.strip(), r.stderr.strip())
    assert r.returncode == 0 and "rechnungscheck" in r.stdout.lower()

    # 2. demo (run inside a temp working dir so nothing leaks)
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run([str(exe), "demo"], cwd=td, capture_output=True, text=True, timeout=60)
        print("[2] demo:", r.returncode)
        if r.returncode != 0:
            print(r.stdout, r.stderr)
        assert r.returncode == 0
        assert "6 approved, 1 need review, 3 rejected" in r.stdout, r.stdout

    # 3. Foreign EU VAT ID (dynamic stdnum.at.uid + schwifty AT IBAN)
    with tempfile.TemporaryDirectory() as td:
        inbox = Path(td) / "in"
        out = Path(td) / "out"
        inbox.mkdir()
        (inbox / "austria.xml").write_text(AUSTRIAN_CII, encoding="utf-8")
        r = subprocess.run(
            [str(exe), "run", "--inbox", str(inbox), "--out", str(out), "--no-delivery-note-required"],
            cwd=td, capture_output=True, text=True, timeout=60,
        )
        print("[3] Austrian VAT + IBAN:", r.returncode)
        if r.returncode != 0 or "1 approved" not in r.stdout:
            print(r.stdout, r.stderr)
        assert r.returncode == 0 and "1 approved" in r.stdout

    # 4. Local web server (`serve --no-browser`)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        proc = subprocess.Popen(
            [str(exe), "serve", "--no-browser", "--host", "127.0.0.1", "--port", str(port),
             "--inbox", str(Path(td) / "inbox"), "--out", str(Path(td) / "output")],
            cwd=td, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            ready = False
            for _ in range(60):
                if proc.poll() is not None:
                    out_s, err_s = proc.communicate(timeout=5)
                    raise RuntimeError(f"Server exited early ({proc.returncode}): {out_s}\n{err_s}")
                try:
                    with urllib.request.urlopen(base + "/api/status", timeout=2) as resp:
                        if resp.status == 200:
                            st = json.loads(resp.read().decode("utf-8"))
                            assert "version" in st
                            ready = True
                            break
                except Exception:
                    time.sleep(0.5)
            assert ready, "Server did not become ready within 30s"

            with urllib.request.urlopen(base + "/", timeout=5) as resp:
                html = resp.read().decode("utf-8")
                assert resp.status == 200 and "RechnungsCheck" in html

            req = urllib.request.Request(base + "/api/demo", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                demo = json.loads(resp.read().decode("utf-8"))
                assert resp.status == 200 and demo["approved"] == 6 and demo["rejected"] == 3
            print(f"[4] Web UI smoke test passed on {base} (demo: 6 approved, 1 review, 3 rejected)")
        finally:
            if sys.platform == 'win32':
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    print("\nALL FROZEN EXE SMOKE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
