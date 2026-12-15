"""3-way matching: Bestellung (PO number) <-> Lieferschein <-> Rechnung."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from ..models import DeliveryNote, Invoice, Issue, Reason, Severity

WARN = Severity.WARNING


def notes_for_invoice(inv: Invoice, notes: list[DeliveryNote]) -> list[DeliveryNote]:
    """A note belongs to an invoice if it is referenced, references the invoice, or shares the PO."""
    refs = {r.strip().lower() for r in inv.delivery_note_refs}
    out = []
    for n in notes:
        if n.note_number and n.note_number.strip().lower() in refs:
            out.append(n)
        elif n.invoice_ref and inv.invoice_number and n.invoice_ref.strip().lower() == inv.invoice_number.strip().lower():
            out.append(n)
        elif n.po_number and inv.po_number and n.po_number.strip().lower() == inv.po_number.strip().lower():
            out.append(n)
    return out


def note_key(n: DeliveryNote) -> str:
    return n.note_number or f"obj{id(n)}"


def match_invoice_to_notes(inv: Invoice, notes: list[DeliveryNote],
                           consumed: Optional[dict] = None, shared: bool = False) -> list[Issue]:
    """Compare billed vs delivered quantity per SKU.

    `consumed` maps (note_key, sku) -> quantity already billed by EARLIER invoices in the same batch,
    so partial invoicing against one delivery note is not double counted. `shared` = the notes are
    used by several invoices; then "billed less than delivered" is expected and not reported.
    """
    consumed = consumed if consumed is not None else {}
    skus_billed = {li.sku for li in inv.line_items if li.sku}
    if not skus_billed:
        return []  # services / no article numbers: nothing to match deterministically
    if not notes:
        return [Issue(code=Reason.NO_DELIVERY_NOTE, severity=WARN,
                      message="Goods invoice but no matching delivery note found", field="delivery_note_refs")]

    billed: dict[str, Decimal] = {}
    for li in inv.line_items:
        if li.sku:
            billed[li.sku] = billed.get(li.sku, Decimal("0")) + li.quantity

    def available(n: DeliveryNote, sku: str) -> Decimal:
        total = sum((ln.quantity_delivered for ln in n.lines if ln.sku == sku), Decimal("0"))
        return max(total - consumed.get((note_key(n), sku), Decimal("0")), Decimal("0"))

    out: list[Issue] = []
    for sku, qty in billed.items():
        on_notes = any(ln.sku == sku for n in notes for ln in n.lines)
        avail = sum((available(n, sku) for n in notes), Decimal("0"))
        if not on_notes:
            out.append(Issue(code=Reason.SKU_NOT_DELIVERED, severity=WARN,
                             message=f"{sku}: billed {qty} but not on any delivery note", field=sku))
        elif qty > avail:
            out.append(Issue(code=Reason.QTY_OVERBILLED, severity=WARN,
                             message=f"{sku}: billed {qty}, delivered (not yet billed) {avail}", field=sku))
        elif qty < avail and not shared:
            out.append(Issue(code=Reason.QTY_UNDERBILLED, severity=WARN,
                             message=f"{sku}: billed {qty}, delivered {avail} (partial billing?)", field=sku))
        # allocate this invoice's quantity to the notes, first come first served
        remaining = qty
        for n in notes:
            take = min(remaining, available(n, sku))
            if take > 0:
                consumed[(note_key(n), sku)] = consumed.get((note_key(n), sku), Decimal("0")) + take
                remaining -= take
    return out
