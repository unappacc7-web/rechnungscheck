"""Score the text-only reader against embedded-XML ground truth, on hybrid (ZUGFeRD/Factur-X) PDFs.

    python scripts/benchmark_text_reader.py <folder-with-sample-pdfs> [<more folders> ...]

The embedded XML is the exact answer; the visible page is read WITHOUT the XML. Reports, per field, how often the
text reader gets it right. Credit notes and PDFs without invoice wording are skipped.
"""
import sys, collections, json
from decimal import Decimal as D
from pathlib import Path
from docpipe.ingest import load_document
from docpipe.extract import extract_xml
from docpipe.extract.textparse import parse_invoice_text, looks_like_invoice

roots = [Path(a) for a in sys.argv[1:]]
fields = ["invoice_number","issue_date","total_net","total_tax","total_gross","supplier_iban","supplier_vat_id"]
hit = collections.Counter(); tot = collections.Counter(); wrong = collections.defaultdict(list); n = 0; allok = 0; rows=[]
for root in roots:
    for p in sorted(root.rglob("*.pdf")):
        if "ZUGFeRDv1" in str(p) or "fatturaPA" in str(p): continue
        raw = load_document(p)
        if not raw.xml_bytes or len(raw.text.strip()) < 50: continue
        try: truth = extract_xml(raw.xml_bytes).invoice
        except Exception: continue
        if truth is None or not looks_like_invoice(raw.text) or truth.is_credit_note: continue
        got = parse_invoice_text(raw.text).invoice
        n += 1; ok_all = True; res = {}
        for f in fields:
            t = getattr(truth, f); g = getattr(got, f)
            if t is None: continue
            tot[f] += 1
            same = (str(g).replace(" ","") == str(t).replace(" ","")) if not isinstance(t, D) else (g is not None and abs(g - t) <= D("0.01"))
            res[f] = same
            if same: hit[f] += 1
            else: ok_all = False; wrong[f].append((p.name[:40], str(t)[:22], str(g)[:22]))
        allok += ok_all; rows.append((p.name, ok_all))
print(f"hybrid PDFs scored: {n} | all 7 fields correct: {allok} ({100*allok//max(n,1)}%)")
for f in fields: print(f"  {f:16s} {hit[f]:3d}/{tot[f]:3d} = {100*hit[f]//max(tot[f],1):3d}%")
if "-v" in sys.argv or True:
    for f in ["total_tax","total_gross","total_net","invoice_number"]:
        print(f"\n  wrong {f} (first 5):", wrong[f][:5])
