"""Optional local-LLM fallback (Ollama). Bounded AI:

- only called when explicitly enabled and the deterministic paths yielded nothing
- output is parsed as strings -> Decimal, then goes through the SAME deterministic validators
- result is always flagged LOW_CONFIDENCE, so a human confirms it
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from decimal import Decimal
from typing import Optional

from .. import config
from ..models import Extraction, Invoice, LineItem
from .xmlutil import dec, dec_or, parse_date

PROMPT = """You extract data from a German supplier invoice. Return ONLY JSON, no prose.
Use null for anything you cannot read. Numbers as plain strings with a dot as decimal separator.
Schema:
{{"invoice_number": str|null, "issue_date": "YYYY-MM-DD"|null, "due_date": "YYYY-MM-DD"|null,
 "supplier_name": str|null, "supplier_iban": str|null, "supplier_vat_id": str|null,
 "supplier_tax_number": str|null, "po_number": str|null,
 "total_net": str|null, "total_tax": str|null, "total_gross": str|null,
 "line_items": [{{"sku": str|null, "description": str, "quantity": str, "unit_price": str,
                  "net_amount": str, "vat_rate": str}}]}}
INVOICE TEXT:
{text}
"""


def _call_ollama(prompt: str) -> str:
    body = json.dumps({"model": config.OLLAMA_MODEL, "prompt": prompt, "stream": False,
                       "format": "json", "options": {"temperature": 0}}).encode()
    req = urllib.request.Request(config.OLLAMA_URL, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=config.OLLAMA_TIMEOUT_S) as resp:
        return json.loads(resp.read())["response"]


def extract_with_llm(text: str, caller=_call_ollama) -> Optional[Extraction]:
    """`caller` is injectable so tests never need a running model."""
    try:
        raw = caller(PROMPT.format(text=text[:12000]))
        data = json.loads(raw)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, OSError):
        return None
    if not isinstance(data, dict):
        return None

    def d(key: str) -> Optional[Decimal]:
        v = data.get(key)
        return dec(str(v)) if v is not None else None

    inv = Invoice(
        invoice_number=data.get("invoice_number"),
        issue_date=parse_date(data.get("issue_date")),
        due_date=parse_date(data.get("due_date")),
        supplier_name=data.get("supplier_name"),
        supplier_iban=(data.get("supplier_iban") or "").replace(" ", "") or None,
        supplier_vat_id=data.get("supplier_vat_id"),
        supplier_tax_number=data.get("supplier_tax_number"),
        po_number=data.get("po_number"),
        total_net=d("total_net"), total_tax=d("total_tax"), total_gross=d("total_gross"),
    )
    inv.amount_due = inv.total_gross
    for i, li in enumerate(data.get("line_items") or [], start=1):
        try:
            inv.line_items.append(LineItem(
                position=i, sku=li.get("sku"), description=li.get("description") or "",
                quantity=dec_or(dec(str(li.get("quantity"))), Decimal("0")),
                unit_price=dec_or(dec(str(li.get("unit_price"))), Decimal("0")),
                net_amount=dec_or(dec(str(li.get("net_amount"))), Decimal("0")),
                vat_rate=dec_or(dec(str(li.get("vat_rate"))), Decimal("19")),
            ))
        except (AttributeError, TypeError):
            continue
    return Extraction(invoice=inv, method="llm", confidence=0.6,
                      notes=[f"extracted by local LLM {config.OLLAMA_MODEL}; needs human confirmation"])
