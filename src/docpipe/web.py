"""Local browser UI for doc-pipeline (100% offline, standard library only, strictly 127.0.0.1 by default)."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import threading
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from . import __version__, config
from .export import export_approved, export_decisions, export_review_queue
from .ingest import ocr_available
from .models import Decision, Extraction, Reason, Status
from .pipeline import collect_files, process_batch
from .review_queue import ReviewStore
from .samples import write_demo_inbox

ALLOWED_UPLOAD_EXTS = {".pdf", ".xml", ".json", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB per file
DEFAULT_PAGE_SIZE = 25


def _ollama_reachable(timeout_s: float = 0.25) -> bool:
    try:
        base = config.OLLAMA_URL.rsplit("/api/", 1)[0]
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def _sanitize_upload_name(raw_name: str) -> str:
    name = urllib.parse.unquote(raw_name or "").replace("\\", "/").split("/")[-1].strip()
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name)
    name = name.lstrip(".")
    return name or "document.pdf"


def _save_upload_immutable(inbox: Path, raw_name: str, data: bytes) -> tuple[str, bool]:
    inbox.mkdir(parents=True, exist_ok=True)
    name = _sanitize_upload_name(raw_name)
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTS:
        raise ValueError(f"Unsupported file type: {ext or '(none)'}")
    new_sha = hashlib.sha256(data).hexdigest()
    target = inbox / name
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() == new_sha:
            return target.name, True
        stem, suffix = Path(name).stem, Path(name).suffix
        idx = 1
        while True:
            cand = inbox / f"{stem}_{idx}{suffix}"
            if not cand.exists():
                target = cand
                break
            if hashlib.sha256(cand.read_bytes()).hexdigest() == new_sha:
                return cand.name, True
            idx += 1
    target.write_bytes(data)
    return target.name, False


def _extract_summary(extraction_json: Optional[str]) -> Optional[dict]:
    if not extraction_json:
        return None
    ex = Extraction.model_validate_json(extraction_json)
    if ex.invoice is not None:
        inv = ex.invoice
        return {
            "kind": "invoice",
            "method": ex.method,
            "confidence": ex.confidence,
            "invoice_number": inv.invoice_number,
            "issue_date": str(inv.issue_date) if inv.issue_date else None,
            "due_date": str(inv.due_date) if inv.due_date else None,
            "supplier_name": inv.supplier_name,
            "supplier_vat_id": inv.supplier_vat_id,
            "supplier_tax_number": inv.supplier_tax_number,
            "supplier_iban": inv.supplier_iban,
            "currency": inv.currency,
            "total_net": str(inv.total_net) if inv.total_net is not None else None,
            "total_tax": str(inv.total_tax) if inv.total_tax is not None else None,
            "total_gross": str(inv.total_gross) if inv.total_gross is not None else None,
            "is_credit_note": inv.is_credit_note,
            "is_kleinunternehmer": inv.is_kleinunternehmer,
            "line_count": len(inv.line_items),
        }
    if ex.delivery_note is not None:
        dn = ex.delivery_note
        return {
            "kind": "delivery_note",
            "method": ex.method,
            "confidence": ex.confidence,
            "note_number": dn.note_number,
            "date": str(dn.date) if dn.date else None,
            "po_number": dn.po_number,
            "line_count": len(dn.lines),
        }
    return {"kind": "unknown", "method": ex.method, "confidence": ex.confidence}


def _safe_child(root: Path, name: str) -> Optional[Path]:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    base = root.resolve()
    cand = (base / name).resolve()
    if cand.parent != base or not cand.is_file():
        return None
    return cand


class AppContext:
    def __init__(self, inbox: Path, out: Path, db: Optional[Path] = None,
                 check_ollama: bool = True):
        self.inbox = Path(inbox)
        self.out = Path(out)
        self.db = Path(db) if db else self.out / config.DB_FILENAME
        self.check_ollama = check_ollama
        self.lock = threading.Lock()
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.out.mkdir(parents=True, exist_ok=True)
        ReviewStore(self.db)

    def store(self) -> ReviewStore:
        return ReviewStore(self.db)

    def status_payload(self) -> dict:
        store = self.store()
        st = store.stats()
        pending = store.pending()
        clean_n = 0
        issue_codes: set[str] = set()
        for r in pending:
            codes = {i["code"] for i in json.loads(r["issues_json"])}
            issue_codes.update(codes)
            if codes == {Reason.TEXT_READING_UNVERIFIED.value}:
                clean_n += 1
        return {
            "version": __version__,
            "inbox": str(self.inbox.resolve()),
            "out": str(self.out.resolve()),
            "inbox_files": len(collect_files(self.inbox)),
            "ocr_available": ocr_available(),
            "ollama_reachable": _ollama_reachable() if self.check_ollama else False,
            "ollama_model": config.OLLAMA_MODEL,
            "clean_pending": clean_n,
            "issue_codes": sorted(issue_codes),
            **st,
        }

    def queue_payload(self, status: str = "", issue: str = "", query: str = "",
                      clean_only: bool = False, page: int = 1,
                      page_size: int = DEFAULT_PAGE_SIZE) -> dict:
        page = max(1, page)
        page_size = max(1, min(page_size, 200))
        rows = self.store().pending_filtered(status=status, issue=issue, query=query, clean_only=clean_only)
        total = len(rows)
        pages = max(1, (total + page_size - 1) // page_size)
        if page > pages:
            page = pages
        start = (page - 1) * page_size
        slice_rows = rows[start:start + page_size]
        items = []
        for r in slice_rows:
            issues = json.loads(r["issues_json"])
            codes = {i["code"] for i in issues}
            has_file = _safe_child(self.inbox, r["source"]) is not None
            items.append({
                "id": r["id"],
                "source": r["source"],
                "doc_type": r["doc_type"],
                "status": r["status"],
                "created_at": r["created_at"],
                "issues": issues,
                "is_clean": codes == {Reason.TEXT_READING_UNVERIFIED.value},
                "summary": _extract_summary(r["extraction_json"]),
                "preview_url": f"/api/file/{urllib.parse.quote(r['source'])}" if has_file else None,
            })
        return {"items": items, "total": total, "page": page, "pages": pages, "page_size": page_size}

    def processed_payload(self, query: str = "", limit: int = 250) -> list[dict]:
        rows = self.store().recent_processed(limit=limit, query=query)
        return [dict(r) for r in rows]

    def exports_payload(self) -> list[dict]:
        files = []
        for p in sorted(self.out.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and p.suffix.lower() in {".csv", ".json"}:
                st = p.stat()
                files.append({
                    "name": p.name,
                    "size": st.st_size,
                    "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "url": f"/api/export/{urllib.parse.quote(p.name)}",
                })
        return files

    def run_pipeline(self, require_delivery_note: bool = False, use_llm: bool = False,
                     use_ocr: bool = False, auto_approve_text: bool = False) -> dict:
        with self.lock:
            store = self.store()
            files = collect_files(self.inbox)
            if not files:
                return {"new_count": 0, "skipped_count": 0, "approved": 0, "needs_review": 0,
                        "rejected": 0, "exports": []}
            all_decisions = process_batch(
                files, store, use_llm=use_llm, require_delivery_note=require_delivery_note,
                auto_approve_text=auto_approve_text, use_ocr=use_ocr,
            )
            skipped = [d for d in all_decisions if any(i.code is Reason.DUPLICATE_FILE for i in d.issues)]
            decisions = [d for d in all_decisions if d not in skipped]
            exports: list[str] = []
            if decisions:
                tag = datetime.now().strftime("%Y%m%d_%H%M%S")
                approved_invs = [d for d in decisions if d.status is Status.AUTO_APPROVED and d.doc_type == "invoice"]
                if approved_invs:
                    csv_p, json_p = export_approved(decisions, self.out, tag)
                    exports.extend([csv_p.name, json_p.name])
                dec_p = export_decisions(decisions, self.out, tag)
                exports.append(dec_p.name)
            c = Counter(d.status for d in decisions)
            return {
                "new_count": len(decisions),
                "skipped_count": len(skipped),
                "approved": c[Status.AUTO_APPROVED],
                "needs_review": c[Status.NEEDS_REVIEW],
                "rejected": c[Status.REJECTED],
                "exports": exports,
            }

    def resolve_item(self, item_id: int, resolution: str, note: str = "") -> dict:
        if resolution not in {"approved", "rejected"}:
            raise ValueError("resolution must be 'approved' or 'rejected'")
        with self.lock:
            store = self.store()
            row = store.get(item_id)
            if row is None or not store.resolve(item_id, resolution, note):
                raise KeyError(f"No open review item #{item_id}")
            exported = None
            if resolution == "approved" and row["extraction_json"]:
                ex = Extraction.model_validate_json(row["extraction_json"])
                if ex.invoice:
                    d = Decision(source=row["source"], sha256=row["sha256"], doc_type=row["doc_type"],
                                 status=Status(row["status"]), extraction=ex, approval="manual")
                    tag = datetime.now().strftime("%Y%m%d_%H%M%S") + f"_manual{item_id}"
                    csv_p, _ = export_approved([d], self.out, tag)
                    exported = csv_p.name
            return {"ok": True, "id": item_id, "resolution": resolution, "exported": exported}

    def approve_clean(self) -> dict:
        with self.lock:
            store = self.store()
            clean = store.pending_filtered(clean_only=True)
            decisions = []
            with store.transaction():
                for r in clean:
                    ex = Extraction.model_validate_json(r["extraction_json"]) if r["extraction_json"] else None
                    if ex is None or ex.invoice is None:
                        continue
                    d = Decision(source=r["source"], sha256=r["sha256"], doc_type=r["doc_type"],
                                 status=Status(r["status"]), extraction=ex, approval="manual")
                    if store.resolve(r["id"], "approved", "bulk approval via web UI (text-reading confirmation only)"):
                        decisions.append(d)
            exported = None
            if decisions:
                tag = datetime.now().strftime("%Y%m%d_%H%M%S") + "_bulk"
                csv_p, _ = export_approved(decisions, self.out, tag)
                exported = csv_p.name
            return {"approved_count": len(decisions), "exported": exported}

    def reject_filtered(self, status: str = "", issue: str = "", query: str = "",
                        clean_only: bool = False, note: str = "") -> dict:
        with self.lock:
            store = self.store()
            rows = store.pending_filtered(status=status, issue=issue, query=query, clean_only=clean_only)
            ids = [r["id"] for r in rows]
            count = store.resolve_many(ids, "rejected", note or "bulk rejected via web UI")
            return {"rejected_count": count}

    def export_review_csv(self) -> dict:
        with self.lock:
            rows = self.store().pending()
            path = export_review_queue(rows, self.out)
            return {"count": len(rows), "file": path.name, "url": f"/api/export/{urllib.parse.quote(path.name)}"}

    def load_demo(self) -> dict:
        with self.lock:
            created = write_demo_inbox(self.inbox)
        run_res = self.run_pipeline(require_delivery_note=True, use_llm=False, use_ocr=False)
        run_res["demo_files"] = created
        return run_res


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RechnungsCheck - Local German Invoice Checker</title>
<style>
  :root {
    --bg: #f6f7f9; --card: #ffffff; --border: #e2e6ed; --text: #1b2230; --muted: #5d677a;
    --accent: #1d4ed8; --accent-hover: #1e40af;
    --ok-bg: #dcfce7; --ok-fg: #166534;
    --rev-bg: #fef3c7; --rev-fg: #92400e;
    --rej-bg: #fee2e2; --rej-fg: #991b1b;
    --skip-bg: #e5e7eb; --skip-fg: #374151;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.45; }
  header { background: #111827; color: #f9fafb; padding: 14px 24px; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; }
  header h1 { margin: 0; font-size: 1.15rem; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .pill { font-size: 0.72rem; padding: 2px 8px; border-radius: 999px; background: #1f2937; color: #9ca3af; font-weight: 500; }
  .pill.on { background: #064e3b; color: #a7f3d0; }
  main { max-width: 1180px; margin: 20px auto; padding: 0 20px 40px; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 18px; }
  .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }
  .kpi .label { font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  .kpi .val { font-size: 1.65rem; font-weight: 700; margin-top: 2px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 18px; margin-bottom: 18px; }
  .dropzone { border: 2px dashed #94a3b8; border-radius: 10px; padding: 26px; text-align: center; cursor: pointer; background: #f8fafc; transition: all .15s; }
  .dropzone.drag { border-color: var(--accent); background: #eff6ff; }
  .dropzone p { margin: 4px 0; color: var(--muted); font-size: 0.92rem; }
  .dropzone strong { color: var(--text); }
  .controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-top: 14px; justify-content: space-between; }
  .checks { display: flex; flex-wrap: wrap; gap: 14px; font-size: 0.88rem; color: var(--text); }
  .checks label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
  .btns { display: flex; flex-wrap: wrap; gap: 8px; }
  button, .btn { appearance: none; border: 1px solid var(--border); background: var(--card); color: var(--text); padding: 8px 14px; border-radius: 7px; font-size: 0.88rem; font-weight: 500; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px; }
  button:hover:not(:disabled), .btn:hover { background: #f8fafc; }
  button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  button.primary:hover:not(:disabled) { background: var(--accent-hover); }
  button.ok { background: #15803d; color: #fff; border-color: #15803d; }
  button.ok:hover:not(:disabled) { background: #166534; }
  button.danger { background: #b91c1c; color: #fff; border-color: #b91c1c; }
  button.danger:hover:not(:disabled) { background: #991b1b; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border); margin-bottom: 14px; }
  .tab { border: none; border-bottom: 2px solid transparent; border-radius: 0; background: none; padding: 10px 14px; color: var(--muted); font-weight: 600; }
  .tab.active { color: var(--accent); border-bottom-color: var(--accent); }
  .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; margin-bottom: 12px; }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; flex: 1; }
  .filters input, .filters select { padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 0.86rem; background: #fff; color: var(--text); }
  .filters input { min-width: 200px; flex: 1; max-width: 320px; }
  .pager { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 12px; font-size: 0.86rem; color: var(--muted); flex-wrap: wrap; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.74rem; font-weight: 600; text-transform: uppercase; }
  .badge.auto_approved, .badge.ok { background: var(--ok-bg); color: var(--ok-fg); }
  .badge.needs_review { background: var(--rev-bg); color: var(--rev-fg); }
  .badge.rejected { background: var(--rej-bg); color: var(--rej-fg); }
  .badge.skipped { background: var(--skip-bg); color: var(--skip-fg); }
  .item { border: 1px solid var(--border); border-radius: 8px; padding: 14px; margin-bottom: 10px; }
  .item-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
  .item-title { font-weight: 600; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .item-title a { color: var(--accent); text-decoration: none; }
  .item-title a:hover { text-decoration: underline; }
  .summary-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; margin: 10px 0; padding: 10px; background: #f8fafc; border-radius: 6px; font-size: 0.85rem; }
  .summary-grid span { color: var(--muted); font-size: 0.75rem; display: block; }
  .issues { margin: 8px 0 0; padding-left: 18px; font-size: 0.86rem; }
  .issues li { margin: 3px 0; }
  .issue-code { font-family: ui-monospace, Consolas, monospace; font-size: 0.78rem; padding: 1px 5px; border-radius: 4px; background: #f1f5f9; }
  .issue-err { background: var(--rej-bg); color: var(--rej-fg); }
  .item-actions { display: flex; gap: 8px; align-items: center; margin-top: 10px; flex-wrap: wrap; }
  .item-actions input { flex: 1; min-width: 180px; padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 0.85rem; }
  table { width: 100%; border-collapse: collapse; font-size: 0.86rem; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; }
  .toast { padding: 10px 14px; border-radius: 8px; margin-bottom: 14px; font-size: 0.9rem; display: none; }
  .toast.show { display: block; background: #eff6ff; border: 1px solid #bfdbfe; color: #1e3a8a; }
  .toast.err { background: var(--rej-bg); border-color: #fecaca; color: var(--rej-fg); }
  .empty { color: var(--muted); text-align: center; padding: 24px; font-size: 0.92rem; }
  .hidden { display: none; }
</style>
</head>
<body>
<header>
  <h1>RechnungsCheck <span class="pill" id="ver">v0.3.1</span> <span class="pill on">100% Local</span></h1>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <span class="pill" id="pill-ocr">OCR: checking...</span>
    <span class="pill" id="pill-llm">Ollama: checking...</span>
  </div>
</header>

<main>
  <div id="toast" class="toast"></div>

  <div class="kpis">
    <div class="kpi"><div class="label">Inbox Files</div><div class="val" id="k-inbox">0</div></div>
    <div class="kpi"><div class="label">Open Review</div><div class="val" id="k-pending">0</div></div>
    <div class="kpi"><div class="label">Auto-Approved</div><div class="val" id="k-auto">0</div></div>
    <div class="kpi"><div class="label">Manual Approved</div><div class="val" id="k-manual">0</div></div>
    <div class="kpi"><div class="label">Rejected</div><div class="val" id="k-rej">0</div></div>
  </div>

  <div class="card">
    <div id="dropzone" class="dropzone">
      <strong>Drop invoices or delivery notes here</strong> (or click to browse)
      <p>Supports ZUGFeRD 1.x &amp; 2.x / Factur-X / XRechnung (PDF, XML), plain PDFs, delivery-note JSON, and scanned images (PNG, JPG, TIFF). Originals in <code>inbox/</code> are never modified.</p>
      <input type="file" id="file-input" multiple accept=".pdf,.xml,.json,.png,.jpg,.jpeg,.tif,.tiff" class="hidden">
    </div>
    <div class="controls">
      <div class="checks">
        <label><input type="checkbox" id="opt-no-dn" checked> No delivery note required</label>
        <label><input type="checkbox" id="opt-ocr"> Enable local OCR (scans)</label>
        <label><input type="checkbox" id="opt-llm"> Use local Ollama fallback</label>
      </div>
      <div class="btns">
        <button id="btn-demo">Load Demo Invoices</button>
        <button id="btn-run" class="primary">Run Inbox</button>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="tabs">
      <button class="tab active" data-tab="queue">Review Queue (<span id="t-queue">0</span>)</button>
      <button class="tab" data-tab="exports">Exports (<span id="t-exports">0</span>)</button>
      <button class="tab" data-tab="processed">Processed Ledger (<span id="t-proc">0</span>)</button>
    </div>

    <div id="panel-queue">
      <div class="toolbar">
        <div class="filters">
          <input type="search" id="f-search" placeholder="Search file, invoice #, supplier...">
          <select id="f-status">
            <option value="">All statuses</option>
            <option value="clean">Clean text-only</option>
            <option value="needs_review">Needs review</option>
            <option value="rejected">Rejected</option>
          </select>
          <select id="f-issue">
            <option value="">All issues</option>
          </select>
        </div>
        <div class="btns">
          <button id="btn-export-queue">Export Queue CSV</button>
          <button id="btn-approve-clean" class="ok" disabled>Approve All Clean</button>
          <button id="btn-reject-filtered" class="danger" disabled>Reject Filtered (<span id="n-filtered">0</span>)</button>
        </div>
      </div>
      <div id="clean-hint" style="font-size:0.84rem;color:var(--muted);margin-bottom:10px"></div>
      <div id="queue-list"></div>
      <div class="pager" id="pager">
        <span id="pager-info"></span>
        <div class="btns">
          <button id="btn-prev" disabled>Previous</button>
          <button id="btn-next" disabled>Next</button>
        </div>
      </div>
    </div>

    <div id="panel-exports" class="hidden">
      <div id="exports-list"></div>
    </div>

    <div id="panel-processed" class="hidden">
      <div class="toolbar">
        <div class="filters">
          <input type="search" id="p-search" placeholder="Filter processed files or invoice #...">
        </div>
      </div>
      <div id="processed-list"></div>
    </div>
  </div>
</main>

<script>
const $ = (id) => document.getElementById(id);
const state = { page: 1, pages: 1, totalFiltered: 0 };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

function showToast(msg, isErr = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast show" + (isErr ? " err" : "");
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function currentFilters() {
  const stVal = $("f-status").value;
  return {
    q: $("f-search").value.trim(),
    status: (stVal === "needs_review" || stVal === "rejected") ? stVal : "",
    clean: stVal === "clean" ? "1" : "",
    issue: $("f-issue").value,
  };
}

function queueUrl() {
  const f = currentFilters();
  const p = new URLSearchParams();
  p.set("page", String(state.page));
  p.set("page_size", "25");
  if (f.q) p.set("q", f.q);
  if (f.status) p.set("status", f.status);
  if (f.clean) p.set("clean", "1");
  if (f.issue) p.set("issue", f.issue);
  return "/api/queue?" + p.toString();
}

async function refreshQueueOnly() {
  const qData = await api(queueUrl());
  state.page = qData.page;
  state.pages = qData.pages;
  state.totalFiltered = qData.total;
  $("n-filtered").textContent = qData.total;
  $("btn-reject-filtered").disabled = qData.total === 0;
  $("pager-info").textContent = qData.total
    ? `Showing page ${qData.page} of ${qData.pages} (${qData.total} matching open item(s))`
    : "";
  $("btn-prev").disabled = qData.page <= 1;
  $("btn-next").disabled = qData.page >= qData.pages;
  renderQueue(qData.items);
}

async function refreshProcessedOnly() {
  const pq = $("p-search").value.trim();
  const url = pq ? ("/api/processed?q=" + encodeURIComponent(pq)) : "/api/processed";
  const proc = await api(url);
  $("t-proc").textContent = proc.length;
  renderProcessed(proc);
}

async function refreshAll() {
  const [st, qData, exportsList, proc] = await Promise.all([
    api("/api/status"),
    api(queueUrl()),
    api("/api/exports"),
    api("/api/processed" + ($("p-search").value.trim() ? ("?q=" + encodeURIComponent($("p-search").value.trim())) : "")),
  ]);
  $("ver").textContent = "v" + st.version;
  $("k-inbox").textContent = st.inbox_files;
  $("k-pending").textContent = st.pending;
  $("k-auto").textContent = st.auto_approved;
  $("k-manual").textContent = st.manual_approved;
  $("k-rej").textContent = st.rejected;
  $("t-queue").textContent = st.pending;
  $("t-exports").textContent = exportsList.length;
  $("t-proc").textContent = proc.length;

  const pOcr = $("pill-ocr");
  pOcr.textContent = st.ocr_available ? "OCR: Tesseract ready" : "OCR: not installed";
  pOcr.className = "pill" + (st.ocr_available ? " on" : "");

  const pLlm = $("pill-llm");
  pLlm.textContent = st.ollama_reachable ? ("Ollama: " + st.ollama_model) : "Ollama: offline";
  pLlm.className = "pill" + (st.ollama_reachable ? " on" : "");

  const sel = $("f-issue");
  const prevIssue = sel.value;
  sel.innerHTML = '<option value="">All issues</option>' +
    (st.issue_codes || []).map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
  if ((st.issue_codes || []).includes(prevIssue)) sel.value = prevIssue;

  $("btn-approve-clean").disabled = st.clean_pending === 0;
  $("clean-hint").textContent = st.clean_pending > 0
    ? `${st.clean_pending} item(s) have no issues other than text-reading confirmation.`
    : "Review each item below before approving or rejecting.";

  state.page = qData.page;
  state.pages = qData.pages;
  state.totalFiltered = qData.total;
  $("n-filtered").textContent = qData.total;
  $("btn-reject-filtered").disabled = qData.total === 0;
  $("pager-info").textContent = qData.total
    ? `Showing page ${qData.page} of ${qData.pages} (${qData.total} matching open item(s))`
    : "";
  $("btn-prev").disabled = qData.page <= 1;
  $("btn-next").disabled = qData.page >= qData.pages;

  renderQueue(qData.items);
  renderExports(exportsList);
  renderProcessed(proc);
}

function renderQueue(items) {
  const el = $("queue-list");
  if (!items.length) {
    el.innerHTML = '<div class="empty">No matching open review items. Drop files above or click "Load Demo Invoices" to test.</div>';
    return;
  }
  el.innerHTML = items.map((it) => {
    const s = it.summary || {};
    const titleLink = it.preview_url
      ? `<a href="${esc(it.preview_url)}" target="_blank" rel="noopener">${esc(it.source)}</a>`
      : esc(it.source);
    let summaryHtml = "";
    if (s.kind === "invoice") {
      summaryHtml = `<div class="summary-grid">
        <div><span>Invoice #</span>${esc(s.invoice_number || "-")}</div>
        <div><span>Date</span>${esc(s.issue_date || "-")}</div>
        <div><span>Supplier</span>${esc(s.supplier_name || "-")}</div>
        <div><span>Net / Tax / Gross</span>${esc(s.total_net ?? "?")} + ${esc(s.total_tax ?? "?")} = <strong>${esc(s.total_gross ?? "?")} ${esc(s.currency || "")}</strong></div>
        <div><span>VAT ID / Tax #</span>${esc(s.supplier_vat_id || s.supplier_tax_number || "-")}</div>
        <div><span>Method</span>${esc(s.method)} (${Math.round((s.confidence || 0) * 100)}%)</div>
      </div>`;
    }
    const issuesHtml = `<ul class="issues">${it.issues.map((i) =>
      `<li><span class="issue-code ${i.severity === "error" ? "issue-err" : ""}">${esc(i.code)}</span> ${esc(i.message)}</li>`
    ).join("")}</ul>`;
    return `<div class="item" data-id="${it.id}">
      <div class="item-head">
        <div class="item-title">#${it.id} <span class="badge ${esc(it.status)}">${esc(it.status)}</span> ${titleLink}</div>
        <span style="font-size:0.78rem;color:var(--muted)">${esc(it.doc_type)} | ${esc(it.created_at)}</span>
      </div>
      ${summaryHtml}
      ${issuesHtml}
      <div class="item-actions">
        <input type="text" id="note-${it.id}" placeholder="Optional reviewer note (e.g. verified with supplier)">
        <button class="ok" onclick="resolveItem(${it.id}, 'approved')">Approve &amp; Export</button>
        <button class="danger" onclick="resolveItem(${it.id}, 'rejected')">Reject</button>
      </div>
    </div>`;
  }).join("");
}

function renderExports(files) {
  const el = $("exports-list");
  if (!files.length) {
    el.innerHTML = '<div class="empty">No exports generated yet.</div>';
    return;
  }
  el.innerHTML = `<table><thead><tr><th>File</th><th>Size</th><th>Modified</th><th></th></tr></thead><tbody>` +
    files.map((f) => `<tr>
      <td><code>${esc(f.name)}</code></td>
      <td>${(f.size / 1024).toFixed(1)} KB</td>
      <td>${esc(f.modified)}</td>
      <td><a class="btn" href="${esc(f.url)}">Download</a></td>
    </tr>`).join("") + `</tbody></table>`;
}

function renderProcessed(rows) {
  const el = $("processed-list");
  if (!rows.length) {
    el.innerHTML = '<div class="empty">No matching processed documents.</div>';
    return;
  }
  el.innerHTML = `<table><thead><tr><th>File</th><th>Type</th><th>Invoice #</th><th>Status</th><th>Processed (UTC)</th></tr></thead><tbody>` +
    rows.map((r) => `<tr>
      <td>${esc(r.source)}</td>
      <td>${esc(r.doc_type)}</td>
      <td>${esc(r.invoice_number || "-")}</td>
      <td><span class="badge ${esc(r.status)}">${esc(r.status)}</span></td>
      <td>${esc(r.processed_at)}</td>
    </tr>`).join("") + `</tbody></table>`;
}

async function resolveItem(id, resolution) {
  try {
    const note = ($("note-" + id)?.value || "").trim();
    const res = await api(`/api/review/${id}/resolve`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({resolution, note}),
    });
    showToast(res.exported
      ? `Item #${id} ${resolution}. Exported to ${res.exported}.`
      : `Item #${id} marked ${resolution}.`);
    await refreshAll();
  } catch (e) { showToast(e.message, true); }
}

async function runInbox() {
  $("btn-run").disabled = true;
  showToast("Processing inbox...");
  try {
    const res = await api("/api/run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        require_delivery_note: !$("opt-no-dn").checked,
        use_ocr: $("opt-ocr").checked,
        use_llm: $("opt-llm").checked,
      }),
    });
    showToast(`Processed ${res.new_count} new file(s): ${res.approved} approved, ${res.needs_review} review, ${res.rejected} rejected (${res.skipped_count} skipped).`);
    state.page = 1;
    await refreshAll();
  } catch (e) { showToast(e.message, true); }
  finally { $("btn-run").disabled = false; }
}

async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  let uploaded = 0, existing = 0;
  const total = fileList.length;
  for (let i = 0; i < total; i++) {
    const f = fileList[i];
    if (total > 3) showToast(`Uploading ${i + 1} / ${total}: ${f.name}...`);
    try {
      const res = await api("/api/upload", {
        method: "POST",
        headers: {"X-Filename": encodeURIComponent(f.name)},
        body: f,
      });
      if (res.already_existed) existing++; else uploaded++;
    } catch (e) {
      showToast(`Upload failed for ${f.name}: ${e.message}`, true);
      return;
    }
  }
  showToast(`Added ${uploaded} file(s) to inbox (${existing} already present). Running checks...`);
  await runInbox();
}

$("btn-run").addEventListener("click", runInbox);

$("btn-demo").addEventListener("click", async () => {
  $("btn-demo").disabled = true;
  try {
    const res = await api("/api/demo", {method: "POST"});
    showToast(`Demo loaded: ${res.approved} approved, ${res.needs_review} review, ${res.rejected} rejected (${res.skipped_count} already seen).`);
    state.page = 1;
    await refreshAll();
  } catch (e) { showToast(e.message, true); }
  finally { $("btn-demo").disabled = false; }
});

$("btn-approve-clean").addEventListener("click", async () => {
  try {
    const res = await api("/api/review/approve-clean", {method: "POST"});
    showToast(res.exported
      ? `Bulk-approved ${res.approved_count} clean item(s). Exported to ${res.exported}.`
      : "No clean items to approve.");
    await refreshAll();
  } catch (e) { showToast(e.message, true); }
});

$("btn-reject-filtered").addEventListener("click", async () => {
  const n = state.totalFiltered;
  if (!n) return;
  if (!window.confirm(`Mark all ${n} currently filtered open item(s) as rejected? Originals in inbox/ are never deleted.`)) {
    return;
  }
  try {
    const f = currentFilters();
    const res = await api("/api/review/reject-filtered", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        status: f.status,
        issue: f.issue,
        q: f.q,
        clean_only: f.clean === "1",
        note: "bulk rejected via web UI",
      }),
    });
    showToast(`Rejected ${res.rejected_count} filtered item(s).`);
    state.page = 1;
    await refreshAll();
  } catch (e) { showToast(e.message, true); }
});

$("btn-export-queue").addEventListener("click", async () => {
  try {
    const res = await api("/api/review/export", {method: "POST"});
    showToast(`Exported ${res.count} open item(s) to ${res.file}.`);
    await refreshAll();
    window.location.href = res.url;
  } catch (e) { showToast(e.message, true); }
});

let searchTimer = null;
$("f-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.page = 1; refreshQueueOnly().catch((e) => showToast(e.message, true)); }, 180);
});
$("f-status").addEventListener("change", () => { state.page = 1; refreshQueueOnly().catch((e) => showToast(e.message, true)); });
$("f-issue").addEventListener("change", () => { state.page = 1; refreshQueueOnly().catch((e) => showToast(e.message, true)); });
$("btn-prev").addEventListener("click", () => { if (state.page > 1) { state.page--; refreshQueueOnly().catch((e) => showToast(e.message, true)); } });
$("btn-next").addEventListener("click", () => { if (state.page < state.pages) { state.page++; refreshQueueOnly().catch((e) => showToast(e.message, true)); } });

let procTimer = null;
$("p-search").addEventListener("input", () => {
  clearTimeout(procTimer);
  procTimer = setTimeout(() => refreshProcessedOnly().catch((e) => showToast(e.message, true)), 180);
});

const dz = $("dropzone");
const fi = $("file-input");
dz.addEventListener("click", () => fi.click());
fi.addEventListener("change", () => { uploadFiles(fi.files); fi.value = ""; });
dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("drag"); uploadFiles(e.dataTransfer.files); });

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    ["queue", "exports", "processed"].forEach((t) => {
      $("panel-" + t).classList.toggle("hidden", btn.dataset.tab !== t);
    });
  });
});

refreshAll().catch((e) => showToast(e.message, true));
</script>
</body>
</html>
"""


def make_server(inbox: Path, out: Path, db: Optional[Path] = None,
                host: str = config.DEFAULT_HOST, port: int = config.DEFAULT_PORT,
                check_ollama: bool = True) -> ThreadingHTTPServer:
    ctx = AppContext(inbox=inbox, out=out, db=db, check_ollama=check_ollama)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, payload, status: int = HTTPStatus.OK):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD_BYTES:
                raise ValueError(f"Payload exceeds limit ({MAX_UPLOAD_BYTES // (1024 * 1024)} MB)")
            return self.rfile.read(length) if length > 0 else b""

        def _read_json(self) -> dict:
            raw = self._read_body()
            return json.loads(raw.decode("utf-8")) if raw else {}

        def _serve_file(self, root: Path, raw_name: str, attachment: bool = False, allowed_exts=None):
            name = urllib.parse.unquote(raw_name)
            path = _safe_child(root, name)
            if path is None or (allowed_exts and path.suffix.lower() not in allowed_exts):
                self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
                return
            ctype, _ = mimetypes.guess_type(path.name)
            data = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if attachment:
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                body = INDEX_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/status":
                self._send_json(ctx.status_payload()); return
            if path == "/api/queue":
                self._send_json(ctx.queue_payload(
                    status=(qs.get("status") or [""])[0],
                    issue=(qs.get("issue") or [""])[0],
                    query=(qs.get("q") or [""])[0],
                    clean_only=(qs.get("clean") or [""])[0] in ("1", "true"),
                    page=int((qs.get("page") or ["1"])[0]),
                    page_size=int((qs.get("page_size") or [str(DEFAULT_PAGE_SIZE)])[0]),
                )); return
            if path == "/api/processed":
                self._send_json(ctx.processed_payload(query=(qs.get("q") or [""])[0])); return
            if path == "/api/exports":
                self._send_json(ctx.exports_payload()); return
            if path.startswith("/api/file/"):
                self._serve_file(ctx.inbox, path[len("/api/file/"):], attachment=False); return
            if path.startswith("/api/export/"):
                self._serve_file(ctx.out, path[len("/api/export/"):], attachment=True, allowed_exts={".csv", ".json"}); return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/upload":
                    data = self._read_body()
                    raw_name = self.headers.get("X-Filename") or "upload.pdf"
                    saved, existed = _save_upload_immutable(ctx.inbox, raw_name, data)
                    self._send_json({"ok": True, "filename": saved, "already_existed": existed})
                    return
                if path == "/api/run":
                    body = self._read_json()
                    res = ctx.run_pipeline(
                        require_delivery_note=bool(body.get("require_delivery_note", False)),
                        use_llm=bool(body.get("use_llm", False)),
                        use_ocr=bool(body.get("use_ocr", False)),
                        auto_approve_text=bool(body.get("auto_approve_text", False)),
                    )
                    self._send_json(res); return
                if path == "/api/demo":
                    self._send_json(ctx.load_demo()); return
                if path == "/api/review/approve-clean":
                    self._send_json(ctx.approve_clean()); return
                if path == "/api/review/reject-filtered":
                    body = self._read_json()
                    res = ctx.reject_filtered(
                        status=str(body.get("status") or ""),
                        issue=str(body.get("issue") or ""),
                        query=str(body.get("q") or ""),
                        clean_only=bool(body.get("clean_only", False)),
                        note=str(body.get("note") or ""),
                    )
                    self._send_json(res); return
                if path == "/api/review/export":
                    self._send_json(ctx.export_review_csv()); return
                m = re.fullmatch(r"/api/review/(\d+)/resolve", path)
                if m:
                    body = self._read_json()
                    res = ctx.resolve_item(int(m.group(1)), body.get("resolution", ""), body.get("note", ""))
                    self._send_json(res); return
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            except KeyError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_json({"error": f"{type(exc).__name__}: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    server = ThreadingHTTPServer((host, port), Handler)
    server.ctx = ctx
    return server


def serve(inbox: Path, out: Path, db: Optional[Path] = None,
          host: str = config.DEFAULT_HOST, port: int = config.DEFAULT_PORT,
          open_browser: bool = True) -> int:
    server = None
    last_err: Optional[OSError] = None
    ports_to_try = range(port, port + 10) if port == config.DEFAULT_PORT else [port]
    for p in ports_to_try:
        try:
            server = make_server(inbox=inbox, out=out, db=db, host=host, port=p)
            break
        except OSError as exc:
            last_err = exc
    if server is None:
        print(f"Could not bind {host}:{port}: {last_err}")
        return 1
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"RechnungsCheck v{__version__} running locally at {url}")
    print(f"  Inbox:  {Path(inbox).resolve()}")
    print(f"  Output: {Path(out).resolve()}")
    print("  Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0
