"""Namespace-agnostic helpers (CII and UBL use different prefixes/URIs)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def children(el, name: str) -> list:
    return [c for c in el if local(c.tag) == name]


def find(el, path: str):
    """First element at a '/'-separated local-name path, or None."""
    cur = [el]
    for part in path.split("/"):
        nxt = []
        for c in cur:
            nxt.extend(children(c, part))
        if not nxt:
            return None
        cur = nxt
    return cur[0]


def findall(el, path: str) -> list:
    cur = [el]
    for part in path.split("/"):
        nxt = []
        for c in cur:
            nxt.extend(children(c, part))
        cur = nxt
    return cur


def text(el, path: str = "") -> Optional[str]:
    node = find(el, path) if path else el
    if node is None or node.text is None:
        return None
    t = node.text.strip()
    return t or None


def dec(value: Optional[str]) -> Optional[Decimal]:
    """Decimal from a string only (never from float)."""
    if value is None:
        return None
    try:
        return Decimal(value.strip())
    except (InvalidOperation, AttributeError):
        return None


def dec_at(el, path: str) -> Optional[Decimal]:
    return dec(text(el, path))


def dec_or(value: Optional[Decimal], default: Decimal) -> Decimal:
    """Return `value` unless it is None (unlike `value or default`, preserves Decimal('0'))."""
    return value if value is not None else default


def parse_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    v = value.strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    return None


def iter_descendants(el) -> Iterable:
    yield from el.iter()
