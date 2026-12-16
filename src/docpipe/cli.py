"""docpipe run | review | demo | serve"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import __version__, config
from .export import export_approved, export_decisions, export_review_queue
from .models import Decision, Extraction, Reason, Status
from .pipeline import collect_files, process_batch
from .review_queue import ReviewStore
from .samples import write_demo_inbox
from .web import serve

ICON = {Status.AUTO_APPROVED: "OK    ", Status.NEEDS_REVIEW: "REVIEW", Status.REJECTED: "REJECT"}


def _run(inbox: Path, out: Path, db: Path, use_llm: bool, require_dn: bool = True,
         auto_text: bool = False, use_ocr: bool = False) -> int:
    store = ReviewStore(db)
    files = collect_files(inbox)
    if not files:
        print(f"No supported files in {inbox}")
        return 0
    all_decisions = process_batch(files, store, use_llm=use_llm, require_delivery_note=require_dn,
                                  auto_approve_text=auto_text, use_ocr=use_ocr)
    skipped = [d for d in all_decisions if any(i.code is Reason.DUPLICATE_FILE for i in d.issues)]
    decisions = [d for d in all_decisions if d not in skipped]
    for d in decisions:
        print(f"[{ICON[d.status]}] {d.source:<32} {d.doc_type}")
        for i in d.issues:
            print(f"           - {i.code.value}: {i.message}")
    for d in skipped:
        print(f"[SKIP  ] {d.source:<32} already processed (same SHA-256)")
    c = Counter(d.status for d in decisions)
    print(f"\n{len(decisions)} new documents: {c[Status.AUTO_APPROVED]} approved, "
          f"{c[Status.NEEDS_REVIEW]} need review, {c[Status.REJECTED]} rejected; {len(skipped)} skipped")
    if decisions:
        tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        approved = [d for d in decisions if d.status is Status.AUTO_APPROVED and d.doc_type == "invoice"]
        if approved:
            csv_path, json_path = export_approved(decisions, out, tag)
            print(f"Exported: {csv_path}  {json_path}")
        else:
            print("No invoices were approved, so no approved_*.csv was written.")
        print(f"Decision log: {export_decisions(decisions, out, tag)}")
    print(f"Review queue: {db}  (docpipe review list)")
    return 0


def _summary(extraction_json) -> str:
    if not extraction_json:
        return ""
    inv = Extraction.model_validate_json(extraction_json).invoice
    if inv is None:
        return ""
    parts = [f"no. {inv.invoice_number or '?'}", str(inv.issue_date or "?"), inv.supplier_name or "supplier ?",
             f"net {inv.total_net if inv.total_net is not None else '?'} + tax {inv.total_tax if inv.total_tax is not None else '?'}"
             f" = gross {inv.total_gross if inv.total_gross is not None else '?'} {inv.currency}"]
    return " | ".join(parts)


def _manual_decision(row) -> Optional[Decision]:
    ex = Extraction.model_validate_json(row["extraction_json"]) if row["extraction_json"] else None
    if ex is None or ex.invoice is None:
        return None
    return Decision(source=row["source"], sha256=row["sha256"], doc_type=row["doc_type"],
                    status=Status(row["status"]), extraction=ex, approval="manual")


def _issue_codes(row) -> set:
    return {i["code"] for i in json.loads(row["issues_json"])}


def _review_export(store, out: Path) -> int:
    rows = store.pending()
    path = export_review_queue(rows, out)
    print(f"{len(rows)} open items written to {path}")
    return 0


def _approve_clean(store, out: Path, assume_yes: bool) -> int:
    clean = [r for r in store.pending() if _issue_codes(r) == {"TEXT_READING_UNVERIFIED"}]
    print(f"{len(clean)} open items have no issue except 'please confirm the amounts read from the PDF text'.")
    if not clean:
        return 0
    if not assume_yes and input("Approve all of them? Only do this after checking the review export. Type yes: ").strip().lower() != "yes":
        print("Nothing changed.")
        return 1
    decisions = []
    with store.transaction():
        for r in clean:
            d = _manual_decision(r)
            if d and store.resolve(r["id"], "approved", "bulk approval: only the text-reading confirmation was open"):
                decisions.append(d)
    if decisions:
        csv_path, _ = export_approved(decisions, out, datetime.now().strftime("%Y%m%d_%H%M%S") + "_bulk")
        print(f"Approved {len(decisions)} items. Exported: {csv_path}")
    return 0


def _review(args) -> int:
    store = ReviewStore(args.db)
    if args.action == "export":
        return _review_export(store, args.out)
    if args.action == "approve-clean":
        return _approve_clean(store, args.out, args.yes)
    if args.action == "list":
        rows = store.pending()
        if not rows:
            print("Review queue is empty.")
        for r in rows:
            issues = json.loads(r["issues_json"])
            print(f"#{r['id']:<4} {r['status']:<12} {r['source']}")
            summary = _summary(r["extraction_json"])
            if summary:
                print(f"       read as: {summary}")
            for i in issues:
                print(f"       - {i['code']}: {i['message']}")
        return 0
    row = store.get(args.id)
    ok = store.resolve(args.id, args.action, args.note or "")
    print("Resolved." if ok else "No such open item.")
    if ok and args.action == "approved" and row is not None and row["extraction_json"]:
        ex = Extraction.model_validate_json(row["extraction_json"])
        if ex.invoice:
            d = Decision(source=row["source"], sha256=row["sha256"], doc_type=row["doc_type"],
                         status=Status(row["status"]), extraction=ex, approval="manual")
            tag = datetime.now().strftime("%Y%m%d_%H%M%S") + f"_manual{args.id}"
            csv_path, _ = export_approved([d], args.out, tag)
            print(f"Exported (manual approval): {csv_path}")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="rechnungscheck")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="process every supported file in the inbox (originals are never modified)")
    r.add_argument("--inbox", type=Path, default=Path("inbox"))
    r.add_argument("--out", type=Path, default=Path("output"))
    r.add_argument("--db", type=Path, default=None)
    r.add_argument("--llm", action="store_true", help=f"allow local Ollama fallback ({config.OLLAMA_MODEL})")
    r.add_argument("--ocr", action="store_true", help="enable local Tesseract OCR for scanned PDFs and images")
    r.add_argument("--no-delivery-note-required", action="store_true",
                   help="do not flag goods invoices that have no delivery note (still compares when one exists)")
    r.add_argument("--auto-approve-text", action="store_true",
                   help="allow auto-approval of invoices read from PDF text (default: they always go to review). "
                        "Only enable after checking accuracy on your own invoices.")
    v = sub.add_parser("review", help="inspect / resolve the human review queue")
    v.add_argument("action", choices=["list", "export", "approve-clean", "approved", "rejected"])
    v.add_argument("id", nargs="?", type=int)
    v.add_argument("--note")
    v.add_argument("--db", type=Path, default=Path("output") / config.DB_FILENAME)
    v.add_argument("--out", type=Path, default=Path("output"))
    v.add_argument("--yes", action="store_true", help="approve-clean: do not ask for confirmation")
    sub.add_parser("demo", help="run on built-in synthetic documents")
    s = sub.add_parser("serve", help="start the local browser UI (127.0.0.1 only)")
    s.add_argument("--inbox", type=Path, default=Path("inbox"))
    s.add_argument("--out", type=Path, default=Path("output"))
    s.add_argument("--db", type=Path, default=None)
    s.add_argument("--host", default=config.DEFAULT_HOST)
    s.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    s.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    args = ap.parse_args(argv)

    if args.cmd == "run":
        return _run(args.inbox, args.out, args.db or args.out / config.DB_FILENAME, args.llm,
                    not args.no_delivery_note_required, args.auto_approve_text, args.ocr)
    if args.cmd == "review":
        if args.action in ("approved", "rejected") and args.id is None:
            ap.error("review approved|rejected needs an item id")
        return _review(args)
    if args.cmd == "serve":
        return serve(args.inbox, args.out, args.db or args.out / config.DB_FILENAME,
                     host=args.host, port=args.port, open_browser=not args.no_browser)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        write_demo_inbox(tmp_p / "inbox")
        return _run(tmp_p / "inbox", Path("output") / "demo", tmp_p / config.DB_FILENAME, False)


if __name__ == "__main__":
    sys.exit(main())
