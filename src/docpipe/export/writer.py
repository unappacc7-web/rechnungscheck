"""CSV + JSON export of approved documents and review queue. CSV cells are neutralised against formula injection."""
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Iterable

from ..models import Decision, Extraction, Status

FIELDS = ["source", "invoice_number", "issue_date", "due_date", "supplier_name", "supplier_vat_id",
          "supplier_tax_number", "supplier_iban", "po_number", "currency",
          "total_net", "total_tax", "total_gross", "amount_due", "extraction_method", "approval"]

REVIEW_FIELDS = ["id", "status", "file", "invoice_number", "date", "supplier",
                 "currency", "net", "tax", "gross", "issues"]


def safe_cell(value) -> str:
    s = "" if value is None else str(value)
    stripped = s.lstrip(" ")
    if stripped[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") and not _is_number(stripped):
        return "'" + s
    return s


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def unique_path(out_dir: Path, stem: str, ext: str) -> Path:
    cand = out_dir / f"{stem}{ext}"
    idx = 1
    while cand.exists():
        cand = out_dir / f"{stem}_{idx}{ext}"
        idx += 1
    return cand


def export_approved(decisions: list[Decision], out_dir: Path, tag: str = "") -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = [d for d in decisions
            if (d.status is Status.AUTO_APPROVED or d.approval == "manual") and d.doc_type == "invoice"
            and d.extraction and d.extraction.invoice]
    stem = f"approved_{tag}" if tag else "approved"
    csv_path = unique_path(out_dir, stem, ".csv") if tag else out_dir / f"{stem}.csv"
    json_path = csv_path.with_suffix(".json")
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(FIELDS)
        for d in rows:
            inv = d.extraction.invoice
            vals = {**inv.model_dump(), "source": d.source, "extraction_method": d.extraction.method,
                    "approval": d.approval}
            w.writerow([safe_cell(vals.get(k)) for k in FIELDS])
    json_path.write_text(
        json.dumps([json.loads(d.model_dump_json()) for d in rows], indent=2, ensure_ascii=False),
        encoding="utf-8")
    return csv_path, json_path


def export_decisions(decisions: list[Decision], out_dir: Path, tag: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"decisions_{tag}" if tag else "decisions"
    path = unique_path(out_dir, stem, ".json") if tag else out_dir / f"{stem}.json"
    summary = [{"source": d.source, "doc_type": d.doc_type, "status": d.status.value,
                "issues": [{"code": i.code.value, "severity": i.severity.value, "message": i.message}
                           for i in d.issues]} for d in decisions]
    path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def export_review_queue(rows: Iterable, out_dir: Path, tag: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = tag or datetime.now().strftime("%Y%m%d_%H%M%S")
    path = unique_path(out_dir, f"review_queue_{ts}", ".csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(REVIEW_FIELDS)
        for r in rows:
            inv = Extraction.model_validate_json(r["extraction_json"]).invoice if r["extraction_json"] else None
            codes = sorted({i["code"] for i in json.loads(r["issues_json"])})
            vals = [
                r["id"], r["status"], r["source"],
                inv.invoice_number if inv else "", inv.issue_date if inv else "",
                inv.supplier_name if inv else "", inv.currency if inv else "",
                inv.total_net if inv else "", inv.total_tax if inv else "",
                inv.total_gross if inv else "", ",".join(codes),
            ]
            w.writerow([safe_cell(v) for v in vals])
    return path
