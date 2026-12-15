# RechnungsCheck program (incredible)
[![Tests](https://github.com/unappacc7-web/rechnungscheck/actions/workflows/ci.yml/badge.svg)](https://github.com/unappacc7-web/rechnungscheck/actions/workflows/ci.yml)
**A 100% local, deterministic-first checker for German B2B invoices (ZUGFeRD, Factur-X, XRechnung & plain PDFs) and delivery notes (*Lieferscheine*).**

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![100% Local](https://img.shields.io/badge/privacy-100%25%20local%20%2F%20no%20cloud-brightgreen)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

Uhhh...
RechnungsCheck verifies incoming supplier invoices right on your own PC—no cloud uploads, no API keys, no per-invoice fees, and originals in `inbox/` are never modified.

And the UI also:
![RechnungsCheck Web UI](docs/screenshot.png)
Yeah
---

## Why RechnungsCheck?

* **100% offline & GDPR-friendly:** Runs strictly on `127.0.0.1` with zero external network calls.
* **Deterministic math first (`Decimal` only):** Recomputes line totals, allowances/charges, mixed 19% / 7% / 0% VAT breakdowns, gross totals, and payable amounts without floating-point errors.
* **Structured e-invoices first:** Reads **ZUGFeRD 1.x & 2.x**, **Factur-X**, and **XRechnung** (CII & UBL XML, standalone or embedded in hybrid PDFs) and cross-checks that the visible PDF page matches the embedded XML.
* **Safe by default:** Only structured XML/JSON can hard-reject a document. Plain-PDF text, optional local OCR, and optional local Ollama LLM readings always route to the human **Review Queue** so a misread never silently rejects a valid invoice.
* **3-way matching & duplicate protection:** Matches invoice SKUs against delivery notes (*Lieferscheine*), detects duplicate files (SHA-256) and duplicate supplier invoice numbers, and exports approved invoices to semicolon-delimited German-Excel CSV and JSON.

| Outcome | Meaning |
| :--- | :--- |
| **`auto_approved`** | Every deterministic check passed on trustworthy structured data (XML / JSON) |
| **`needs_review`** | A human must confirm (warning, plain-PDF / OCR / LLM reading, credit note, over-billing, ...) |
| **`rejected`** | Structured document itself is invalid (wrong maths, invalid IBAN/VAT ID, corrupt XML) |

---

## Quick Start (Windows — One Click)

Requires **Python 3.10+** installed with **"Add Python to PATH"** checked.

1. Download or clone this repository (e.g. into `C:\Projects\rechnungscheck`).
2. Double-click **`start.bat`**.
   * On the first run, it automatically creates `.venv`, installs dependencies, runs the 210-test self-check, and opens the local web UI at `http://127.0.0.1:8765`.
3. In the browser UI:
   * Click **Load Demo Invoices** to test immediately on built-in synthetic invoices, or **drag and drop** PDFs / XMLs / delivery-note JSONs.
   * Filter by search term, status, or issue code; inspect parsed totals and click any filename to preview it locally.
   * Click **Approve & Export**, **Reject**, **Approve All Clean**, or **Reject Filtered**, then download CSV/JSON files from the **Exports** tab.

---

## Quick Start (Command Line — Windows / macOS / Linux)

```bash
python -m venv .venv
# Windows:  .venv\Scripts\python.exe -m pip install -e ".[dev]"
# macOS/Linux:
.venv/bin/pip install -e ".[dev]"

pytest -q                         # 210 passing tests
rechnungscheck serve              # launch local browser UI (http://127.0.0.1:8765)
rechnungscheck demo               # run CLI demo on built-in synthetic documents
```

Daily CLI workflow:

```bash
rechnungscheck run --no-delivery-note-required
rechnungscheck review list
rechnungscheck review export                      # writes review_queue_<time>.csv for Excel
rechnungscheck review approve-clean               # bulk-approve clean text-only items
rechnungscheck review approved 3 --note "verified with supplier"
rechnungscheck run --ocr                          # optional local Tesseract OCR for scans
rechnungscheck run --llm                          # optional local Ollama fallback (qwen3.5:9b)
```

*(Note: `docpipe` is also kept as a CLI alias.)*

---

## Optional Add-Ons (100% Local)

### Local OCR for Scanned PDFs & Photos
1. Install [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) with the German (`deu`) language pack and ensure `tesseract` is on your PATH.
2. Install the optional OCR extras:
   ```bash
   pip install -e ".[ocr]"
   ```
3. Enable **Enable local OCR (scans)** in the browser UI or pass `--ocr` on the CLI.

### Local LLM Fallback (Ollama)
1. Install [Ollama](https://ollama.com/) and pull a local model (default in `config.py`: `qwen3.5:9b`).
2. Start `ollama serve`, then tick **Use local Ollama fallback** in the UI or pass `--llm`.
3. Bounded AI rule: the model is only called when regex confidence is low, its output is re-validated by the deterministic core, and it can **never auto-approve**.

---

## What Is Checked

* **Exact `Decimal` arithmetic:** Line math (`qty × unit_price / base_qty ± adjustments`), document-level freight/discounts (*Versandkosten* / *Rabatt*), EXTENDED `GROUP`/`DETAIL`/`INFORMATION` line hierarchies, VAT breakdowns (19% / 7% / 0% + foreign-rate warnings), net + VAT = gross, and payable amount with prepayments/rounding.
* **IDs & tax rules:** IBAN checksum (`schwifty`), EU USt-IdNr checksums (`python-stdnum`), German Steuernummer format, § 19 UStG *Kleinunternehmer* consistency, reverse-charge / intra-EU / zero-rated categories, and RF creditor reference filtering.
* **Hybrid PDF integrity:** Verifies that the visible page of a ZUGFeRD/Factur-X PDF displays the same gross total and invoice number as its embedded XML.
* **Document safety:** Detects credit notes (*Gutschrift* / type 381), non-EUR currencies, inconsistent/future dates, blank `$0.00` templates, and non-invoice documents (bank confirmations, tax letters -> `NOT_AN_INVOICE`).
* **3-way match & duplicates:** Matches invoice SKU quantities to delivery notes (including cumulative partial invoicing across a batch), skips already-processed files by SHA-256 (~1 ms/file), and flags duplicate invoice numbers per supplier.
* **Excel-safe exports:** UTF-8 BOM semicolon CSVs with formula-injection neutralization (`=`, `+`, `-`, `@`) and collision-free timestamped filenames.

---

## Measured Performance (999-File Stress Test)

Tested on a 999-file batch (997 PDFs, 1 PNG, 1 README) with disk-backed SQLite:

* **First run (998 supported files):** `46.2 s` (`46.3 ms/file`) — 983/983 real invoices exact, 14/14 blank templates caught, 0 crashes, 0 wrong approvals.
* **Re-run skip (998 files):** `1.0 s` (`1.0 ms/file`) via pre-parse SHA-256 ledger check.
* **Web UI API on 998-item queue:** `133 ms` for status + paginated page 1 + filter + search.

---

## Project Structure

```text
rechnungscheck/
  setup.bat / start.bat        Windows one-click setup & browser UI launcher
  src/docpipe/
    models.py                  Pydantic v2 contracts & Decimal money types
    config.py                  Tolerances, VAT rates, Ollama & server settings
    ingest/                    Read-only SHA-256, PDF text/lazy layout, optional Tesseract OCR
    extract/                   CII (ZUGFeRD 2.x/XRechnung), UBL, ZUGFeRD 1.x, text regex, optional LLM
    validate/                  Deterministic math, IBAN/VAT/Steuernummer, 3-way match, PDF-vs-XML check
    review_queue/              SQLite (WAL + batch transactions) ledger & review queue
    export/                    German-Excel CSV & JSON exporters (formula-safe)
    pipeline.py                Batch orchestrator & trust policy
    web.py                     Zero-dependency local web UI & JSON API (127.0.0.1)
    cli.py                     CLI commands (run | review | demo | serve)
  tests/                       210 automated tests across 16 suites
  scripts/                     Public corpus evaluator & text-reader benchmark
```

---

## Honest Limits & Disclaimer

* **Not a formal EN 16931 / Schematron schema validator:** Use [Mustang](https://www.mustangproject.org/) or the official KoSIT validator for formal profile/codelist certification.
* **Plain-PDF & OCR paths recover headers and totals only**, not line items, so SKU-level 3-way matching applies to structured XML/JSON invoices.
* **Offline ID checks only:** USt-IdNr is checksum-validated and Steuernummer is format-validated; online VIES/BZSt lookups are intentionally omitted to remain 100% offline.
* **Not tax or legal advice:** RechnungsCheck is a local verification aid, not tax/legal counsel or a GoBD/§ 14 UStG compliance certificate. Retaining original documents (`inbox/`) and audit logs (`output/`) according to statutory retention rules remains your responsibility.

## License

Released under the [MIT License](LICENSE).
