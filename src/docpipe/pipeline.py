"""Orchestrator: load -> extract -> validate -> match -> decide -> persist."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import config
from .extract import extract_document
from .ingest import RawDocument, load_document, safe_name, sha256_file
from .models import Decision, Extraction, Issue, Reason, Severity, Status
from .review_queue import ReviewStore
from .review_queue.store import supplier_key
from .validate import (check_delivery_note, check_invoice, check_visible_matches_xml, match_invoice_to_notes, note_key,
                       notes_for_invoice)


def _status(issues: list[Issue], trusted: bool = True) -> Status:
    if any(i.severity is Severity.ERROR for i in issues):
        return Status.REJECTED if trusted else Status.NEEDS_REVIEW
    if issues:
        return Status.NEEDS_REVIEW
    return Status.AUTO_APPROVED


def _load_issues(raw: RawDocument) -> list[Issue]:
    out = []
    if raw.kind == "unsupported":
        out.append(Issue(code=Reason.UNSUPPORTED_FILE, severity=Severity.WARNING,
                         message=f"Unsupported file type: {raw.path.suffix}"))
    for p in raw.problems:
        is_ocr_problem = raw.kind == "image" or "OCR" in p
        code = Reason.NO_TEXT_LAYER if is_ocr_problem else Reason.PARSE_ERROR
        sev = Severity.WARNING if is_ocr_problem else Severity.ERROR
        out.append(Issue(code=code, severity=sev, message=p))
    return out


def process_batch(paths: Iterable[Path], store: ReviewStore, use_llm: bool = False,
                  llm_caller: Optional[Callable[[str], str]] = None,
                  require_delivery_note: bool = True, auto_approve_text: bool = False,
                  use_ocr: bool = False,
                  ocr_engine: Optional[Callable[[Path], str]] = None) -> list[Decision]:
    entries: list[tuple[Optional[Decision], Optional[RawDocument], Optional[Extraction], list[Issue]]] = []
    seen_in_batch: set[str] = set()

    for p in sorted(Path(x) for x in paths):
        sha = sha256_file(p)
        prev = store.get_processed(sha)
        if prev is not None and prev["doc_type"] != "delivery_note":
            entries.append((
                Decision(
                    source=safe_name(p), sha256=sha, doc_type=prev["doc_type"], status=Status.REJECTED,
                    issues=[Issue(code=Reason.DUPLICATE_FILE, severity=Severity.ERROR,
                                  message="Identical file (same SHA-256) was already processed")],
                ),
                None, None, [],
            ))
            continue
        if sha in seen_in_batch:
            entries.append((
                Decision(
                    source=safe_name(p), sha256=sha, doc_type="unknown", status=Status.REJECTED,
                    issues=[Issue(code=Reason.DUPLICATE_FILE, severity=Severity.ERROR,
                                  message="Identical file (same SHA-256) appeared more than once in this batch")],
                ),
                None, None, [],
            ))
            continue
        seen_in_batch.add(sha)

        raw = load_document(p, use_ocr=use_ocr, ocr_engine=ocr_engine, precomputed_sha=sha)
        issues = _load_issues(raw)
        ex: Optional[Extraction] = None
        if raw.kind != "unsupported":
            try:
                ex = extract_document(raw, use_llm=use_llm, llm_caller=llm_caller)
            except Exception as exc:
                issues.append(Issue(code=Reason.PARSE_ERROR, severity=Severity.ERROR,
                                    message=f"Could not parse {safe_name(p)}: {type(exc).__name__}: {exc}"))
        entries.append((None, raw, ex, issues))

    notes = [ex.delivery_note for fast_d, _, ex, _ in entries if fast_d is None and ex and ex.delivery_note]
    claims: Counter = Counter()
    for fast_d, _, ex, _ in entries:
        if fast_d is None and ex and ex.invoice:
            for n in notes_for_invoice(ex.invoice, notes):
                claims[note_key(n)] += 1
    consumed: dict[tuple[str, str], Decimal] = {}

    decisions: list[Decision] = []
    with store.transaction():
        for fast_d, raw, ex, issues in entries:
            if fast_d is not None:
                decisions.append(fast_d)
                continue
            assert raw is not None
            doc_type = "invoice" if ex and ex.invoice else "delivery_note" if ex and ex.delivery_note else "unknown"

            if store.sha_seen(raw.sha256):
                issues.append(Issue(code=Reason.DUPLICATE_FILE, severity=Severity.ERROR,
                                    message="Identical file (same SHA-256) was already processed"))
                decisions.append(Decision(source=safe_name(raw.path), sha256=raw.sha256, doc_type=doc_type,
                                          status=Status.REJECTED, issues=issues, extraction=ex))
                continue

            if ex is not None and ex.not_an_invoice:
                issues.append(Issue(code=Reason.NOT_AN_INVOICE, severity=Severity.WARNING,
                                    message="Does not look like an invoice or delivery note (no invoice wording "
                                            "found in the text): not processed, please check manually"))

            if ex is not None and doc_type == "unknown" and not issues and not ex.unsupported_reason:
                if raw.kind == "pdf":
                    hint = "enable --ocr (requires Tesseract)" if not use_ocr else "OCR yielded no text"
                    issues.append(Issue(code=Reason.NO_TEXT_LAYER, severity=Severity.WARNING,
                                        message=f"PDF has no text layer and no embedded XML (scan?): {hint}"))

            if ex is not None and ex.unsupported_reason:
                issues.append(Issue(code=Reason.UNSUPPORTED_FILE, severity=Severity.WARNING,
                                    message=f"Unsupported format: {ex.unsupported_reason}"
                                            + ("; fell back to the PDF text layer" if doc_type != "unknown" else "")))

            if ex is not None and doc_type != "unknown" and ex.confidence < config.MIN_CONFIDENCE:
                issues.append(Issue(code=Reason.LOW_CONFIDENCE, severity=Severity.WARNING,
                                    message=f"Extraction confidence {ex.confidence} < {config.MIN_CONFIDENCE} "
                                            f"(method: {ex.method})"))

            if ex and ex.invoice:
                inv = ex.invoice
                issues += check_invoice(inv)
                if raw.kind == "pdf" and raw.xml_bytes and ex.method in ("cii_xml", "ubl_xml", "zugferd1_xml"):
                    issues += check_visible_matches_xml(inv, raw.text)
                skey = supplier_key(inv.supplier_vat_id, inv.supplier_tax_number, inv.supplier_name)
                if inv.invoice_number and skey:
                    prev = store.find_invoice(skey, inv.invoice_number, raw.sha256)
                    if prev is not None:
                        issues.append(Issue(code=Reason.DUPLICATE_INVOICE, severity=Severity.WARNING,
                                            message=f"Invoice {inv.invoice_number} from this supplier already "
                                                    f"seen in {prev['source']}"))
                matched = notes_for_invoice(inv, notes)
                shared = [n for n in matched if claims[note_key(n)] > 1]
                if shared:
                    issues.append(Issue(code=Reason.DELIVERY_NOTE_SHARED, severity=Severity.WARNING,
                                        message="Delivery note(s) " + ", ".join(note_key(n) for n in shared) +
                                                " are claimed by several invoices (partial invoicing?)"))
                matches = match_invoice_to_notes(inv, matched, consumed, shared=bool(shared))
                if not require_delivery_note:
                    matches = [i for i in matches if i.code is not Reason.NO_DELIVERY_NOTE]
                issues += matches
            elif ex and ex.delivery_note:
                issues += check_delivery_note(ex.delivery_note)

            needs_text_confirm = (
                ex is not None and ex.invoice is not None
                and ((ex.method == "pdf_text" and not auto_approve_text) or ex.method == "ocr_text")
                and not any(i.severity is Severity.ERROR or i.severity is Severity.WARNING for i in issues)
            )
            if needs_text_confirm:
                src_label = "local OCR" if ex.method == "ocr_text" else "the PDF's visible text"
                issues.append(Issue(code=Reason.TEXT_READING_UNVERIFIED, severity=Severity.WARNING,
                                    message=f"Read from {src_label}, not from structured data: please confirm the amounts"))
            trusted = ex is None or (ex.method in config.TRUSTED_METHODS and ex.confidence >= config.MIN_CONFIDENCE)
            d = Decision(source=safe_name(raw.path), sha256=raw.sha256, doc_type=doc_type,
                         status=_status(issues, trusted), issues=issues, extraction=ex)
            store.record(d)
            decisions.append(d)
    return decisions


def collect_files(inbox: Path) -> list[Path]:
    exts = {".xml", ".pdf", ".json", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
    return [p for p in sorted(Path(inbox).iterdir()) if p.is_file() and p.suffix.lower() in exts]
