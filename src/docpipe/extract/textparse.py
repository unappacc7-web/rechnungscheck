"""Deterministic regex extraction from a PDF text layer (German & international conventions).

Honest limits: this recovers header fields and totals only, not line items.
Anything not found or not arithmetically consistent lowers `confidence`, which routes the document to review.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from ..models import DeliveryLine, DeliveryNote, Extraction, Invoice
from .xmlutil import parse_date

_CURR_STRIP = re.compile(r"(?:€|\$|£|\bEUR\b|\bUSD\b|\bGBP\b|\bCHF\b|[\s\u00a0\u202f])", re.I)


def parse_german_decimal(raw: str) -> Optional[Decimal]:
    """'1.234,56' -> 1234.56 ; '1234,56' ; '1,234.56' ; '1\'234.50' ; '100,-' -> 100.00. String in, Decimal out."""
    s = _CURR_STRIP.sub("", raw.strip())
    if not s:
        return None
    if s.endswith(",-") or s.endswith(",\u2013"):
        s = s[:-2] + ",00"
    if "'" in s and re.fullmatch(r"-?\d{1,3}(?:'\d{3})+(?:[.,]\d{1,2})?", s):
        s = s.replace("'", "")
    if "," in s and "." in s:
        dec_sep = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec_sep == "," else ","
        s = s.replace(thou, "").replace(dec_sep, ".")
    elif "," in s:
        s = s.replace(",", ".")
    elif "." in s and re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _first(pattern: str, text: str, flags=re.IGNORECASE) -> Optional[str]:
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else None


def _date_after(label_pattern: str, text: str) -> Optional[date]:
    m = re.search(label_pattern + r"[^\d\n]{0,15}(\d{1,2}\.\d{1,2}\.\d{4}|\d{4}-\d{2}-\d{2})",
                  text, re.IGNORECASE)
    return parse_date(m.group(1)) if m else None


IBAN_CANDIDATE = re.compile(r"\b([A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?)\b")


def _find_iban(text: str) -> Optional[str]:
    from schwifty import IBAN
    for m in IBAN_CANDIDATE.finditer(text):
        cand = re.sub(r"\s+", "", m.group(1))
        try:
            IBAN(cand)
        except Exception as exc:
            if type(exc).__name__ == "InvalidCountryCode":
                continue
        return cand
    return None


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.casefold()) if unicodedata.category(c) != "Mn")


INVOICE_WORDS = tuple(_fold(w) for w in (
    "rechnung", "invoice", "gutschrift", "credit note", "faktura", "factur", "fattura", "facture", "fatura",
    "τιμολογ", "πιστωτικο", "rachunek"))


def looks_like_invoice(text: str) -> bool:
    folded = _fold(text)
    return any(w in folded for w in INVOICE_WORDS)


def is_delivery_note(text: str) -> bool:
    head = text[:600].lower()
    return "lieferschein" in head and "rechnung" not in head.split("lieferschein")[0][-40:]


CREDIT_NOTE_HEADING = re.compile(
    r"(?im)^\s*(?:gutschrift|rechnungskorrektur|stornorechnung|korrekturrechnung|credit\s+note|avoir)\b"
    r"|\b(?:gutschrift|rechnungskorrektur|stornorechnung|korrekturrechnung|credit\s+note)\s*(?:nr\.?|nummer|no\.?|#|:|\(\s*381\s*\))",
)
CREDIT_NOTE_EXCLUDE = re.compile(r"gutschriftverfahren|sepa[-\s]?gutschrift|bankgutschrift", re.I)


def _is_credit_note_text(text: str) -> bool:
    head = text[:800]
    for m in CREDIT_NOTE_HEADING.finditer(head):
        ctx = head[max(0, m.start() - 12):m.end() + 18]
        if not CREDIT_NOTE_EXCLUDE.search(ctx):
            return True
    return False


AMOUNT = re.compile(
    r"(?<![\d.,'])("
    r"-?(?:\d{1,3}(?:[.\s\u00a0]\d{3})+|\d+),(?:\d{2}|-|\u2013)"
    r"|-?(?:\d{1,3}(?:[,'\u2019]\d{3})+|\d+)\.\d{2}"
    r")(?![\d])(?!\.\d)"
)

EXCLUDE_LABEL = re.compile(
    r"zuschl|abschl|nachla|rabatt|skonto|anzahl|vorauszahl|fracht|versand|bereits|bezahlt|"
    r"erhalten|offen|saldo|netto\s*preis|nettopreis|einzel|stk|menge", re.I
)
OHNE_TAX_RE = re.compile(r"ohne\s+(?:ust|mwst|umsatzsteuer)|excl\.?\s+(?:vat|tax)", re.I)
DISC_RE = re.compile(r"discount|rabatt|nachlass|skonto", re.I)
SHIP_RE = re.compile(r"shipping|versand|fracht|porto|freight", re.I)
NOT_A_GROSS = re.compile(
    r"sub\s?total|net\s+total|total\s+(?:excl|net|ht|tax|vat|tva)|(?:vat|tax|tva)\s+total|"
    r"zwischensumme|netto|ohne\s+(?:ust|mwst)", re.I
)

_NET_RAW = [
    (0, r"rechnungssumme\s+ohne|summe\s+netto|gesamt(?:betrag|summe)?\s+netto|netto\s*gesamt\w*|nettogesamt\w*|total\s+ht|montant\s+ht"),
    (1, r"netto(?:summe|betrag|wert)?|zwischensumme|summe\s+ohne\s+(?:mwst|ust)|total\s+(?:excl|net)|subtotal|net\s+(?:total|amount)"),
    (2, r"positionssumme|warenwert|summe\s+positionen"),
]
_GROSS_RAW = [
    (0, r"brutto(?:summe|betrag|gesamt\w*)?|summe\s+brutto|gesamt(?:betrag|summe)\s+brutto|rechnungsbetrag|rechnungssumme(?!\s+ohne)|total\s+ttc|montant\s+ttc|net\s+[a\u00e0]\s+payer|gross\s+total"),
    (1, r"gesamt(?:betrag|summe)|endbetrag|zahlbetrag|zu\s+zahlen|f[aä]lliger\s+betrag|zahlungsbetrag|total\s+(?:incl|gross|due)|amount\s+due|invoice\s+total|total"),
]
_TAX_TOTAL_RAW = (
    r"total\s+tva|total\s+taxes?|vat\s+total|steuerbetrag|steuergesamt\w*|summe\s+(?:mwst|ust|umsatzsteuer|steuer)|"
    r"(?:mwst|ust|umsatzsteuer)\s+gesamt|gesamt\s*(?:mwst|ust|umsatzsteuer)|tax\s+total|total\s+(?:tax|vat)"
)
TAX_WORD_RE = re.compile(
    r"(?<![A-Za-z\u00c0-\u017f])(?:mwst\.?|ust\.?|umsatzsteuer|mehrwertsteuer|vat|tva|steuer(?:betrag)?)"
    r"(?!-?\s*id)(?!\s*-?\s*nr)(?!nummer)", re.I
)
RATE_RE = re.compile(r"\(?\s*\d{1,2}(?:[.,]\d{1,2})?\s*%\s*\)?")
TAX_CAT_RE = re.compile(r"(?<![a-z])\(?[a-z]\)\s*\d")
ZERO_PCT_RE = re.compile(r"(?<!\d)0\s*%")
WS_RE = re.compile(r"[\s\u00a0]+")
ALPHA_RE = re.compile(r"[A-Za-z\u00c0-\u017f]")
VAL_STRIP_SINGLE = re.compile(r"€|\$|£|\bEUR\b|\bUSD\b|\bGBP\b|\bCHF\b", re.I)
VAL_STRIP_ROW = re.compile(r"€|\$|£|\bEUR\b|\bUSD\b|\bGBP\b|\bCHF\b|\d{1,2}(?:[.,]\d{1,2})?\s*%", re.I)

NET_LABELS = [(p, re.compile(pat), re.compile(pat.replace(r"\s+", r"\s*"))) for p, pat in _NET_RAW]
GROSS_LABELS = [(p, re.compile(pat), re.compile(pat.replace(r"\s+", r"\s*"))) for p, pat in _GROSS_RAW]
ALL_NG_LABELS = NET_LABELS + GROSS_LABELS
TAX_TOTAL_PAIR = (re.compile(_TAX_TOTAL_RAW), re.compile(_TAX_TOTAL_RAW.replace(r"\s+", r"\s*")))

_HTAB_NET = re.compile(r"netto(?:betrag|summe|wert|gesamt)?|zwischensumme|subtotal|total\s+ht|net\s+total", re.I)
_HTAB_GROSS = re.compile(r"brutto(?:betrag|summe|gesamt)?|gesamt(?:betrag|summe)|rechnungsbetrag|endbetrag|total\s+ttc|gross\s+total", re.I)


def _line_amounts(line: str) -> list[Decimal]:
    out = []
    for m in AMOUNT.finditer(line):
        v = parse_german_decimal(m.group(1))
        if v is not None:
            out.append(v)
    return out


def _value_only_line(line: str) -> list[Decimal]:
    if ALPHA_RE.search(VAL_STRIP_SINGLE.sub("", line)):
        return []
    amts = _line_amounts(line)
    return amts if len(amts) == 1 else []


def _values_only_row(line: str) -> list[Decimal]:
    if ALPHA_RE.search(VAL_STRIP_ROW.sub("", line)):
        return []
    return _line_amounts(line)


def _hit(normal_re: re.Pattern, squashed_re: re.Pattern, low: str, sq: str) -> bool:
    return normal_re.search(low) is not None or squashed_re.search(sq) is not None


def _horizontal_table_amounts(lines: list[str]) -> Optional[tuple[Decimal, Decimal, Decimal]]:
    for idx in range(len(lines) - 1):
        hdr = lines[idx]
        if _line_amounts(hdr):
            continue
        mn, mt, mg = _HTAB_NET.search(hdr), TAX_WORD_RE.search(hdr), _HTAB_GROSS.search(hdr)
        if not (mn and mt and mg):
            continue
        positions = sorted([(mn.start(), "net"), (mt.start(), "tax"), (mg.start(), "gross")])
        if len({p for p, _ in positions}) < 3:
            continue
        vals = _values_only_row(lines[idx + 1])
        if len(vals) != 3:
            continue
        mapped = {role: val for (_, role), val in zip(positions, vals)}
        n, t, g = mapped["net"], mapped["tax"], mapped["gross"]
        if n > 0 and g > 0 and t >= 0 and abs(n + t - g) <= Decimal("0.02") and t <= n * Decimal("0.27") + Decimal("0.05"):
            return n, t, g
    return None


def _merge_colon_lines(lines: list[str]) -> list[str]:
    merged: list[str] = []
    for ln in lines:
        if ln == ":" and merged:
            merged[-1] = merged[-1] + ":"
        else:
            merged.append(ln)
    return merged


def _pair_vertical_value_label_blocks(lines: list[str]) -> list[str]:
    merged = _merge_colon_lines(lines)
    extra: list[str] = []
    n_lines = len(merged)
    i = 0
    while i < n_lines:
        j = i
        while j < n_lines and _value_only_line(merged[j]):
            j += 1
        k = j - i
        if 2 <= k <= 6 and j + k <= n_lines:
            lbls = merged[j:j + k]
            if all(not _line_amounts(lbl) and ALPHA_RE.search(lbl) and len(lbl) <= 45 for lbl in lbls):
                if any(_hit(nr, sr, lbl.lower(), WS_RE.sub("", lbl.lower()))
                       for lbl in lbls for _, nr, sr in ALL_NG_LABELS):
                    for lbl, val in zip(lbls, merged[i:j]):
                        extra.append(f"{lbl} {val}")
                    i = j + k
                    continue
        i = j if j > i else i + 1
    return extra


def _candidates(lines: list[str], labels, gross: bool = False) -> list[tuple[int, Decimal]]:
    found: list[tuple[int, Decimal]] = []
    for idx, line in enumerate(lines):
        low = line.lower()
        sq = WS_RE.sub("", low)
        if EXCLUDE_LABEL.search(low) or EXCLUDE_LABEL.search(sq):
            continue
        if gross and NOT_A_GROSS.search(low):
            continue
        for prio, nr, sr in labels:
            if _hit(nr, sr, low, sq):
                amts = _line_amounts(line)
                if not amts and prio == 0 and idx + 1 < len(lines):
                    amts = _value_only_line(lines[idx + 1])
                if amts:
                    found.append((prio, amts[-1]))
                break
    return found


def _read_amounts(text: str) -> tuple[Optional[Decimal], Optional[Decimal], Optional[Decimal], bool]:
    base_lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    paired_lines = _pair_vertical_value_label_blocks(base_lines)
    lines = base_lines + paired_lines

    nets = _candidates(lines, NET_LABELS)
    grosses = _candidates(lines, GROSS_LABELS, gross=True)

    tax_total: list[tuple[int, Decimal]] = []
    rate_lines: list[Decimal] = []
    for idx, line in enumerate(lines):
        low = line.lower()
        if EXCLUDE_LABEL.search(low):
            continue
        sq = WS_RE.sub("", low)
        is_tax_tot = _hit(TAX_TOTAL_PAIR[0], TAX_TOTAL_PAIR[1], low, sq)
        if not is_tax_tot and (
                any(_hit(nr, sr, low, sq) for _, nr, sr in ALL_NG_LABELS)
                or OHNE_TAX_RE.search(low)):
            continue
        has_tax_word = TAX_WORD_RE.search(low) is not None
        if is_tax_tot:
            amts = _line_amounts(line) or (_value_only_line(lines[idx + 1]) if idx + 1 < len(lines) else [])
            if amts:
                tax_total.append((0, amts[-1]))
        elif has_tax_word and RATE_RE.search(line):
            amts = _line_amounts(line)
            if amts:
                rate_lines.append(amts[-1])
        elif has_tax_word and TAX_CAT_RE.search(low):
            amts = _line_amounts(line)
            if amts:
                rate_lines.append(amts[-1])
        elif has_tax_word:
            amts = _line_amounts(line) or (_value_only_line(lines[idx + 1]) if idx + 1 < len(lines) else [])
            if amts:
                tax_total.append((1, amts[-1]))
    if rate_lines:
        tax_total.append((0, sum(rate_lines, Decimal("0"))))
    low_all = text.lower()
    klein = "§ 19 ustg" in low_all or "§19 ustg" in low_all or "kleinunternehmer" in low_all or "keine umsatzsteuer" in low_all
    if klein or ZERO_PCT_RE.search(text):
        tax_total.append((2, Decimal("0")))

    htab = _horizontal_table_amounts(base_lines)
    if htab:
        nets.insert(0, (0, htab[0]))
        tax_total.insert(0, (0, htab[1]))
        grosses.insert(0, (0, htab[2]))

    best = None
    for np_, n in nets[:12]:
        for tp, t in tax_total[:12]:
            for gp, g in grosses[:12]:
                if g > 0 and abs(n + t - g) <= Decimal("0.02") and n > 0 and (t > 0 or klein or n == g):
                    score = np_ + tp + gp
                    if best is None or score < best[0]:
                        best = (score, n, t, g)
    if best:
        return best[1], best[2], best[3], True
    if klein and not nets and grosses:
        pos = [(gp, g) for gp, g in grosses if g > 0]
        if pos:
            g = min(pos, key=lambda x: x[0])[1]
            return g, Decimal("0"), g, True
    if not tax_total and nets and grosses:
        disc = [a for ln in lines if DISC_RE.search(ln) for a in _line_amounts(ln)[-1:]]
        ship = [a for ln in lines if SHIP_RE.search(ln) for a in _line_amounts(ln)[-1:]]
        for _, sub in nets:
            for _, g in grosses:
                for d in ([Decimal("0")] + disc):
                    for h in ([Decimal("0")] + ship):
                        if g > 0 and abs(sub - d + h - g) <= Decimal("0.02"):
                            return g, Decimal("0"), g, True
    pick = lambda c: min(c, key=lambda x: x[0])[1] if c else None
    return pick(nets), pick(tax_total), pick(grosses), False


ID = r"([A-Z0-9][A-Z0-9\-/_.]{1,30})"
_INV_NUM_PATS = [
    re.compile(r"(?:Rechnungs?-?\s*(?:nummer|nr\.?|no\.?)|Rechnung\s+Nr\.?|Beleg-?\s*(?:nummer|nr\.?)|Invoice\s*(?:no\.?|number|#|nr\.?))\s*[:#]?\s*" + ID, re.I),
    re.compile(r"(?:Handelsrechnung|Rechnung|Gutschrift|Invoice)\s*(?:\(\d+\))?\s*Nr\.?\s*:?\s*" + ID, re.I),
    re.compile(r"(?<![A-Za-z])Nr\.?\s*:?\s*" + ID + r"\s+vom\b", re.I),
    re.compile(r"(?m)^\s*(?:Facture|Invoice|Rechnung|Avoir|Factura)\s+([A-Z]{1,5}[-/]?\d[A-Z0-9\-/_.]{2,})\s*$"),
]
_DATE_SHAPE_RE = re.compile(r"\d{1,2}\.\d{1,2}\.\d{2,4}")


def _invoice_number(text: str) -> Optional[str]:
    for pat in _INV_NUM_PATS:
        for m in pat.finditer(text):
            cand = m.group(1).strip(".")
            if re.search(r"\d", cand) and not _DATE_SHAPE_RE.fullmatch(cand):
                return cand
    return None


MONTHS = {"jan": 1, "feb": 2, "mar": 3, "mär": 3, "maer": 3, "apr": 4, "may": 5, "mai": 5, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "oct": 10, "okt": 10, "nov": 11, "dec": 12, "dez": 12}
MONTH_NAME = r"(?:jan|feb|mar|m[aä]r|maer|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-z\u00e4]*\.?"
NAMED_DATE = re.compile(r"(?:(" + MONTH_NAME + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})|(\d{1,2})(?:st|nd|rd|th)?\.?\s+(" + MONTH_NAME + r")\s+(\d{4}))", re.I)


def _named_dates(text: str) -> list[date]:
    out = []
    for m in NAMED_DATE.finditer(text):
        mon, day, year = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(4), m.group(6))
        month = MONTHS.get(mon.lower().rstrip(".")[:3]) or MONTHS.get(mon.lower().rstrip(".")[:4])
        try:
            out.append(date(int(year), month, int(day)))
        except (TypeError, ValueError):
            continue
    return out


DATE_RE = r"(\d{1,2}[./]\d{1,2}[./]\d{4}|\d{4}-\d{2}-\d{2})"
_INV_DATE_PATS = (
    re.compile(r"\(\d{3}\)\s*" + DATE_RE, re.I),
    re.compile(r"Nr\.?\s*:?\s*[A-Z0-9][A-Z0-9\-/_.]{1,30}\s+vom\s+" + DATE_RE, re.I),
    re.compile(r"(?:Rechnungsdatum|Belegdatum|Ausstellungsdatum|Invoice\s+date|Date\s+de\s+facture|Rechnung\s+vom)[^\d\n]{0,15}" + DATE_RE, re.I),
    re.compile(r"(?<![A-Za-z\u00c0-\u017f])Datum[^\d\n]{0,15}" + DATE_RE, re.I),
)
_NAMED_DATE_LABEL_RE = re.compile(r"(?:Date|Datum|Rechnungsdatum|Invoice date)\s*:?\s*(" + NAMED_DATE.pattern + ")", re.I)


def _invoice_date(text: str) -> Optional[date]:
    for pat in _INV_DATE_PATS:
        m = pat.search(text)
        if m:
            d = parse_date(m.group(1).replace("/", "."))
            if d:
                return d
    m = _NAMED_DATE_LABEL_RE.search(text)
    if m:
        ds = _named_dates(m.group(1))
        if ds:
            return ds[0]
    head = "\n".join(text.splitlines()[:25])
    ds = sorted(set(_named_dates(head)))
    return ds[0] if len(ds) == 1 else None


SELLER_VAT_CTX = re.compile(r"\b(?:unsere|lieferant|verk[aä]ufer|absender|supplier|seller|vendor)\b", re.I)
BUYER_VAT_CTX = re.compile(r"\b(?:ihre|kunde|kunden|empf[aä]nger|k[aä]ufer|buyer|customer|client|bill\s+to|rechnungsadresse)\b", re.I)
_VAT_ID_RE = re.compile(
    r"(?:USt\.?[-\s]*I[Dd]\.?[-\s]*(?:Nr\.?|Nummer)?|Umsatzsteuer[-\s]*(?:Identifikationsnummer|ID|Id\.?-?Nr\.?)|VAT\s*(?:ID|No\.?|number)|Ust\.?-?Nr\.?)"
    r"\s*[:.]?\s*([A-Z]{2}\s?[A-Z0-9]{8,12})", re.IGNORECASE
)
_DE_VAT_BARE_RE = re.compile(r"\bDE\s?\d{9}\b")


def _vat_id(text: str) -> Optional[str]:
    cands: list[tuple[int, int, str]] = []
    for m in _VAT_ID_RE.finditer(text):
        val = re.sub(r"\s+", "", m.group(1)).upper()
        line_start = text.rfind("\n", 0, m.start()) + 1
        same_line_before = text[line_start:m.start()]
        prev_line_start = text.rfind("\n", 0, max(0, line_start - 1)) + 1
        prev_line = text[prev_line_start:line_start] if line_start > 0 else ""
        if SELLER_VAT_CTX.search(same_line_before):
            prio = 0
        elif BUYER_VAT_CTX.search(same_line_before) or BUYER_VAT_CTX.search(prev_line):
            prio = 2
        else:
            prio = 1
        cands.append((prio, m.start(), val))
    if cands:
        seller_or_neutral = [c for c in cands if c[0] < 2]
        if seller_or_neutral:
            best_prio = min(c[0] for c in seller_or_neutral)
            best = [c for c in seller_or_neutral if c[0] == best_prio]
            return best[-1][2]
        return None
    distinct = set(re.sub(r"\s+", "", x) for x in _DE_VAT_BARE_RE.findall(text))
    return distinct.pop() if len(distinct) == 1 else None


_EUR_RE = re.compile(r"\bEUR\b")


def _currency(text: str) -> str:
    if "€" in text or _EUR_RE.search(text):
        return "EUR"
    for sym, code in (("$", "USD"), ("£", "GBP"), ("CHF", "CHF")):
        if sym in text:
            return code
    return "EUR"


TITLE_OR_LABEL = re.compile(
    r"rechnung|invoice|lieferschein|lesbarmachung|^#|:\s*$|^(?:bill|ship|sold)\s+to|^date|^\d|^page|^seite|"
    r"^(?:total|subtotal|balance|item|quantity|rate|amount|notes|terms|menge|preis|summe)\b|[$€£]\s*\d|\d[.,]\d{2}\b", re.I
)
_INLINE_DATE_RE = re.compile(r"\d{1,2}[./]\d{1,2}[./]\d{2,4}")


def _supplier_name(text: str) -> Optional[str]:
    for ln in (l.strip() for l in text.splitlines()):
        if (not ln or len(ln) > 60 or TITLE_OR_LABEL.search(ln) or NAMED_DATE.search(ln)
                or _INLINE_DATE_RE.search(ln) or len(ALPHA_RE.findall(ln)) < 3):
            continue
        return ln
    return None


def parse_invoice_text(text: str) -> Extraction:
    inv = Invoice()
    inv.supplier_name = _supplier_name(text)
    inv.currency = _currency(text)
    inv.invoice_number = _invoice_number(text)
    inv.issue_date = _invoice_date(text)
    inv.due_date = _date_after(r"(?:F[aä]llig(?:keit)?(?:sdatum)?|zahlbar bis|Zahlungsziel|Due date)", text)
    inv.supplier_iban = _find_iban(text)
    inv.supplier_vat_id = _vat_id(text)
    inv.supplier_tax_number = _first(r"Steuer-?\s*(?:nummer|nr\.?)\s*[:.]?\s*(\d{2,3}\s?/\s?\d{3}\s?/\s?\d{4,5}|\d{10,13})", text)
    inv.po_number = _first(r"(?:Bestell-?\s*(?:nummer|nr\.?)|Ihre Bestellung|PO)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,})", text)
    ref = _first(r"Lieferschein-?\s*(?:nummer|nr\.?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,})", text)
    if ref:
        inv.delivery_note_refs.append(ref)
    if _is_credit_note_text(text):
        inv.is_credit_note = True
        inv.type_code = "381"
    inv.total_net, inv.total_tax, inv.total_gross, consistent = _read_amounts(text)
    implausible = (inv.total_net is not None and inv.total_tax is not None and inv.total_net > 0
                   and not (Decimal("0") <= inv.total_tax <= inv.total_net * Decimal("0.27") + Decimal("0.05")))
    if implausible:
        consistent = False
    inv.amount_due = inv.total_gross
    low = text.lower()
    inv.is_kleinunternehmer = "§ 19 ustg" in low or "§19 ustg" in low or "kleinunternehmer" in low
    if inv.is_kleinunternehmer and inv.total_tax is None:
        inv.total_tax = Decimal("0")

    required = [inv.invoice_number, inv.issue_date, inv.total_net, inv.total_tax,
                inv.total_gross, inv.supplier_iban, inv.supplier_vat_id or inv.supplier_tax_number]
    found = sum(1 for r in required if r is not None)
    confidence = round(0.95 * found / len(required), 3)
    notes = ["text-layer extraction: header + totals only, no line items"]
    if not consistent:
        confidence = min(confidence, 0.6)
        notes.append("no consistent and plausible net + tax = gross combination found in the text")
    return Extraction(invoice=inv, method="pdf_text", confidence=confidence, notes=notes)


LINE_RE = re.compile(
    r"^\s*(?:\d+\s+)?(?P<sku>[A-Z0-9][A-Z0-9\-_.]{2,})\s+(?P<desc>.+?)\s+"
    r"(?P<qty>\d+(?:[.,]\d+)?)\s*(?:Stk\.?|St\.?|Stück|Pcs|ST|m|kg|l)?\s*$",
    re.MULTILINE,
)


def parse_delivery_text(text: str) -> Extraction:
    dn = DeliveryNote()
    dn.note_number = _first(r"Lieferschein-?\s*(?:nummer|nr\.?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,})", text)
    dn.date = _date_after(r"(?:Lieferdatum|(?<![A-Za-zäöüÄÖÜß])Datum)", text)
    dn.po_number = _first(r"(?:Bestell-?\s*(?:nummer|nr\.?)|Ihre Bestellung)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,})", text)
    dn.invoice_ref = _first(r"Rechnungs?-?\s*(?:nummer|nr\.?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,})", text)
    for m in LINE_RE.finditer(text):
        q = parse_german_decimal(m.group("qty"))
        if q is not None:
            dn.lines.append(DeliveryLine(sku=m.group("sku"), description=m.group("desc").strip(),
                                         quantity_delivered=q))
    found = [dn.note_number, dn.date, dn.lines or None]
    confidence = round(0.9 * sum(1 for f in found if f) / len(found), 3)
    return Extraction(delivery_note=dn, method="pdf_text", confidence=confidence,
                      notes=["delivery note text extraction (heuristic line parsing)"])
