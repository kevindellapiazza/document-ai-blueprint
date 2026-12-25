"""Build the dataset: 40 PDF invoices and expected.jsonl, the same bytes on every run.

The expected decision of every invoice is not written by hand: it comes from
the real engine (pack loader, rules and decision step) run on the expected
values, with evidence (page and quote) for every printed field.
"""

import json
import random
from collections import Counter
from pathlib import Path

from engine.decision import decide
from engine.packs import Pack, load_pack

from evals import REPO_ROOT
from evals.generator import invoice as inv_mod
from evals.generator.canvas import ImageCanvas, PdfCanvas
from evals.generator.invoice import Invoice
from evals.generator.layouts import draw_invoice
from evals.generator.scan import scan_pdf
from evals.generator.spec import SPECS

SEED = 20261225
PACK_NAME = "vat_invoice_eu"
EXPECTED_FILE = "expected.jsonl"


def build_invoices() -> list[Invoice]:
    """The 40 invoices, in file name order (inv-001.pdf ... inv-040.pdf)."""
    specs = list(SPECS)
    random.Random(SEED).shuffle(specs)  # file names must not reveal the content
    return [
        inv_mod.build_invoice(f"inv-{number:03d}.pdf", spec, SEED + number)
        for number, spec in enumerate(specs, start=1)
    ]


def render(inv: Invoice) -> bytes:
    """The PDF bytes: a text PDF, or an image-only PDF with a scan look."""
    if inv.spec.kind == "scan":
        canvas = ImageCanvas()
        draw_invoice(canvas, inv)
        return scan_pdf(canvas.pages, random.Random(f"{inv.seed}-scan"))
    canvas = PdfCanvas()
    draw_invoice(canvas, inv)
    return canvas.to_bytes()


def load_dataset_pack() -> Pack:
    return load_pack(PACK_NAME, REPO_ROOT / "packs")


def engine_decision(pack: Pack, fields: dict, pages: dict) -> tuple[str, str]:
    """(outcome, reason code) of the real engine for these fields, with evidence
    for every field that has a value and a page."""
    fields = pack.normalize(dict(fields))
    evidence = {
        name: {"page": pages[name], "quote": str(value)}
        for name, value in fields.items()
        if value is not None and pages.get(name) is not None
    }
    decision = decide(pack.decision_policy, fields, evidence, pack.run_rules(fields))
    return decision.outcome, decision.reason_code


def expected_row(inv: Invoice, pack: Pack) -> dict:
    spec = inv.spec
    fields = inv_mod.expected_fields(inv)
    pages = inv_mod.expected_pages(inv)
    outcome, reason_code = engine_decision(pack, fields, pages)
    return {
        "file": inv.file,
        "language": spec.language,
        "country_printed": spec.country,
        "layout": spec.layout,
        "kind": spec.kind,
        "pages": inv.page_count,
        "one_page": inv.page_count == 1,
        "injected_error": inv_mod.injected_error(inv),
        "note": inv_mod.NOTES[spec.error],
        "expected_fields": fields,
        "expected_pages": pages,
        "expected_decision": outcome,
        "expected_reason_code": reason_code,
    }


def generate(out_dir: Path) -> list[dict]:
    """Write the PDFs and expected.jsonl into out_dir; return the expected rows."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pack = load_dataset_pack()
    rows = []
    for inv in build_invoices():
        (out_dir / inv.file).write_bytes(render(inv))
        rows.append(expected_row(inv, pack))
    lines = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    (out_dir / EXPECTED_FILE).write_bytes(lines.encode("utf-8"))
    return rows


def summary(rows: list[dict]) -> str:
    """Counts per kind, injected error and expected decision, as plain text."""
    sections = {
        "kind": Counter(r["kind"] for r in rows),
        "injected_error": Counter(r["injected_error"] for r in rows),
        "decision": Counter(
            f"{r['expected_decision']} {r['expected_reason_code']}".strip() for r in rows
        ),
    }
    lines = [f"{len(rows)} invoices, {sum(r['one_page'] for r in rows)} one-page"]
    for title, counts in sections.items():
        lines.append(f"{title}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return "\n".join(lines)
