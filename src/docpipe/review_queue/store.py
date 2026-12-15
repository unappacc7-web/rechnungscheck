"""SQLite: review queue + processed-document ledger (for duplicate detection)."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional

from ..models import Decision, Reason, Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed (
    sha256 TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    supplier_key TEXT,
    invoice_number TEXT,
    status TEXT NOT NULL,
    processed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_processed_inv ON processed(supplier_key, invoice_number);
CREATE TABLE IF NOT EXISTS review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL,
    source TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    status TEXT NOT NULL,
    issues_json TEXT NOT NULL,
    extraction_json TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT,
    resolution_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_review_open ON review_items(resolved_at, id);
"""


def supplier_key(vat_id: Optional[str], tax_number: Optional[str], name: Optional[str]) -> str:
    base = vat_id or tax_number or name or ""
    return "".join(base.split()).lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ReviewStore:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._mem = sqlite3.connect(self.path) if self.path == ":memory:" else None
        self._tx_conn: Optional[sqlite3.Connection] = None
        if self._mem is not None:
            self._mem.row_factory = sqlite3.Row
        with self._conn() as c:
            if self.path != ":memory:":
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.execute("PRAGMA busy_timeout=5000")
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        if self._tx_conn is not None:
            yield self._tx_conn
            return
        conn = self._mem or sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            if self._mem is None:
                conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self._tx_conn is not None:
            yield self._tx_conn
            return
        conn = self._mem or sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        self._tx_conn = conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            self._tx_conn = None
            if self._mem is None:
                conn.close()

    def get_processed(self, sha: str) -> Optional[sqlite3.Row]:
        with self._conn() as c:
            return c.execute("SELECT * FROM processed WHERE sha256=?", (sha,)).fetchone()

    def sha_seen(self, sha: str) -> bool:
        return self.get_processed(sha) is not None

    def find_invoice(self, skey: str, number: str, exclude_sha: str) -> Optional[sqlite3.Row]:
        with self._conn() as c:
            return c.execute(
                "SELECT * FROM processed WHERE supplier_key=? AND lower(invoice_number)=lower(?) "
                "AND sha256<>? AND doc_type='invoice' LIMIT 1", (skey, number, exclude_sha)).fetchone()

    def record(self, d: Decision) -> Optional[int]:
        inv = d.extraction.invoice if d.extraction else None
        skey = supplier_key(inv.supplier_vat_id, inv.supplier_tax_number, inv.supplier_name) if inv else None
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO processed VALUES (?,?,?,?,?,?,?)",
                      (d.sha256, d.source, d.doc_type, skey, inv.invoice_number if inv else None,
                       d.status.value, _now()))
            if d.status is Status.AUTO_APPROVED:
                return None
            cur = c.execute(
                "INSERT INTO review_items (sha256,source,doc_type,status,issues_json,extraction_json,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (d.sha256, d.source, d.doc_type, d.status.value,
                 "[" + ",".join(i.model_dump_json() for i in d.issues) + "]",
                 d.extraction.model_dump_json() if d.extraction else None, _now()))
            return cur.lastrowid

    def pending(self) -> list[sqlite3.Row]:
        with self._conn() as c:
            return c.execute("SELECT * FROM review_items WHERE resolved_at IS NULL ORDER BY id").fetchall()

    def pending_filtered(self, status: str = "", issue: str = "", query: str = "",
                         clean_only: bool = False) -> list[sqlite3.Row]:
        sql = "SELECT * FROM review_items WHERE resolved_at IS NULL"
        params: list = []
        if status in {Status.NEEDS_REVIEW.value, Status.REJECTED.value}:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id"
        with self._conn() as c:
            rows = c.execute(sql, params).fetchall()
        q_low = (query or "").strip().lower()
        out = []
        for r in rows:
            codes = {i["code"] for i in json.loads(r["issues_json"])}
            if clean_only and codes != {Reason.TEXT_READING_UNVERIFIED.value}:
                continue
            if issue and issue not in codes:
                continue
            if q_low:
                hay = f"{r['id']} {r['source']} {r['issues_json']} {r['extraction_json'] or ''}".lower()
                if q_low not in hay:
                    continue
            out.append(r)
        return out

    def get(self, item_id: int) -> Optional[sqlite3.Row]:
        with self._conn() as c:
            return c.execute("SELECT * FROM review_items WHERE id=?", (item_id,)).fetchone()

    def resolve(self, item_id: int, resolution: str, note: str = "") -> bool:
        if resolution not in {"approved", "rejected"}:
            raise ValueError("resolution must be 'approved' or 'rejected'")
        with self._conn() as c:
            cur = c.execute(
                "UPDATE review_items SET resolved_at=?, resolution=?, resolution_note=? "
                "WHERE id=? AND resolved_at IS NULL", (_now(), resolution, note, item_id))
            return cur.rowcount == 1

    def resolve_many(self, item_ids: Iterable[int], resolution: str, note: str = "") -> int:
        if resolution not in {"approved", "rejected"}:
            raise ValueError("resolution must be 'approved' or 'rejected'")
        ids = [int(x) for x in item_ids]
        if not ids:
            return 0
        now = _now()
        with self.transaction() as c:
            updated = 0
            for item_id in ids:
                cur = c.execute(
                    "UPDATE review_items SET resolved_at=?, resolution=?, resolution_note=? "
                    "WHERE id=? AND resolved_at IS NULL", (now, resolution, note, item_id))
                updated += cur.rowcount
            return updated

    def recent_processed(self, limit: int = 250, query: str = "") -> list[sqlite3.Row]:
        q = (query or "").strip()
        with self._conn() as c:
            if q:
                like = f"%{q}%"
                return c.execute(
                    "SELECT * FROM processed WHERE source LIKE ? OR invoice_number LIKE ? OR status LIKE ? "
                    "ORDER BY processed_at DESC, rowid DESC LIMIT ?",
                    (like, like, like, limit),
                ).fetchall()
            return c.execute(
                "SELECT * FROM processed ORDER BY processed_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()

    def stats(self) -> dict[str, int]:
        with self._conn() as c:
            rows = c.execute("SELECT status, COUNT(*) AS n FROM processed GROUP BY status").fetchall()
            counts = {r["status"]: r["n"] for r in rows}
            pending_n = c.execute("SELECT COUNT(*) FROM review_items WHERE resolved_at IS NULL").fetchone()[0]
            resolved_app = c.execute("SELECT COUNT(*) FROM review_items WHERE resolution='approved'").fetchone()[0]
            resolved_rej = c.execute("SELECT COUNT(*) FROM review_items WHERE resolution='rejected'").fetchone()[0]
        return {
            "total_processed": sum(counts.values()),
            "auto_approved": counts.get(Status.AUTO_APPROVED.value, 0),
            "needs_review": counts.get(Status.NEEDS_REVIEW.value, 0),
            "rejected": counts.get(Status.REJECTED.value, 0),
            "pending": pending_n,
            "manual_approved": resolved_app,
            "manual_rejected": resolved_rej,
        }
