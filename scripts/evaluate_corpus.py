"""Run docpipe over a folder of sample e-invoices (e.g. a clone of github.com/ZUGFeRD/corpus).

    python scripts/evaluate_corpus.py C:\\path\\to\\corpus  [--report corpus_report.csv]

Every file is processed on its own (fresh in-memory ledger), so files cannot influence each other.
Sample corpora use placeholder identifiers (DE123456789, DE0815, fake IBANs); these are reported
separately so they do not hide real problems.
"""
import argparse, collections, csv, sys, time
from pathlib import Path

from docpipe.pipeline import process_batch
from docpipe.review_queue import ReviewStore

PLACEHOLDER = {"INVALID_VAT_ID", "INVALID_IBAN", "INVALID_TAX_NUMBER"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--report", type=Path, default=Path("corpus_report.csv"))
    args = ap.parse_args()
    files = sorted(p for p in args.folder.rglob("*") if p.is_file() and p.suffix.lower() in {".pdf", ".xml"})
    if not files:
        print("No .pdf/.xml files found."); return 1
    rows, t0 = [], time.time()
    for p in files:
        try:
            d = process_batch([p], ReviewStore(":memory:"), require_delivery_note=False)[0]
            issues = [(i.code.value, i.severity.value, i.message) for i in d.issues]
            real_errors = {c for c, sev, _ in issues if sev == "error" and c not in PLACEHOLDER}
            rows.append((str(p.relative_to(args.folder)), d.status.value, d.extraction.method if d.extraction else "",
                         ";".join(sorted({c for c, _, _ in issues})), " | ".join(m for _, _, m in issues)[:300],
                         ";".join(sorted(real_errors))))
        except Exception as exc:                      # a crash is a bug: report it, keep going
            rows.append((str(p.relative_to(args.folder)), "CRASH", "", type(exc).__name__, str(exc)[:300], "CRASH"))
    with open(args.report, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";"); w.writerow(["file", "status", "method", "issue_codes", "messages", "real_errors"]); w.writerows(rows)
    status = collections.Counter(r[1] for r in rows)
    real_err = [r for r in rows if r[5] and r[5] != "CRASH"]
    print(f"{len(rows)} files in {time.time()-t0:.1f}s | crashes: {status['CRASH']}")
    print("status:", dict(status))
    print("issue codes:", collections.Counter(c for r in rows for c in r[3].split(";") if c).most_common(12))
    print(f"files with a real error (not a placeholder ID/IBAN): {len(real_err)}")
    for r in real_err:
        print(f"   {r[0][:70]:70s} {r[5]}")
    print(f"full report: {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
