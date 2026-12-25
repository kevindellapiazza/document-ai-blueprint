"""Synthetic invoice dataset (evals/dataset): same bytes on every run, expected
values and decisions consistent with the real engine, files within the limits."""

import hashlib
import io
import json
import re

import pytest
from pypdf import PdfReader

from engine.decision import decide
from engine.packs import load_pack
from evals import REPO_ROOT
from evals.generator.dataset import EXPECTED_FILE, generate

DATASET_DIR = REPO_ROOT / "evals" / "dataset"
FIELDS = [
    "supplier_vat_id", "vat_rate", "vat_amount", "net_total", "total_amount", "currency",
    "country",
]
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_PAGES = 5


def _hashes(folder) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.iterdir())
    }


@pytest.fixture(scope="session")
def generated(tmp_path_factory):
    """The dataset generated twice, into two empty folders."""
    first, second = tmp_path_factory.mktemp("first"), tmp_path_factory.mktemp("second")
    rows = generate(first)
    generate(second)
    return first, second, rows


@pytest.fixture(scope="session")
def rows():
    lines = (DATASET_DIR / EXPECTED_FILE).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


@pytest.fixture(scope="session")
def readers(rows):
    return {
        row["file"]: PdfReader(io.BytesIO((DATASET_DIR / row["file"]).read_bytes()))
        for row in rows
    }


def test_two_runs_give_the_same_bytes(generated):
    first, second, _ = generated
    assert len(_hashes(first)) == 41
    assert _hashes(first) == _hashes(second)


def test_committed_dataset_matches_the_generator(generated):
    first, _, _ = generated
    assert _hashes(DATASET_DIR) == _hashes(first), (
        "evals/dataset is out of date: run python -m evals.generator --out evals/dataset"
    )


def test_expected_file_lists_every_pdf_once_sorted(rows):
    files = [row["file"] for row in rows]
    assert files == [f"inv-{n:03d}.pdf" for n in range(1, 41)]
    assert sorted(p.name for p in DATASET_DIR.glob("*.pdf")) == files


def test_every_row_has_the_seven_fields_and_their_pages(rows):
    for row in rows:
        assert list(row["expected_fields"]) == FIELDS, row["file"]
        assert list(row["expected_pages"]) == FIELDS, row["file"]
        for name in FIELDS:
            printed = row["expected_fields"][name] is not None
            assert (row["expected_pages"][name] is not None) == printed, (row["file"], name)


def test_expected_decisions_match_the_engine(rows):
    pack = load_pack("vat_invoice_eu", REPO_ROOT / "packs")
    for row in rows:
        fields = pack.normalize(dict(row["expected_fields"]))
        evidence = {
            name: {"page": row["expected_pages"][name], "quote": str(value)}
            for name, value in fields.items()
            if value is not None
        }
        decision = decide(pack.decision_policy, fields, evidence, pack.run_rules(fields))
        assert (decision.outcome, decision.reason_code) == (
            row["expected_decision"], row["expected_reason_code"]
        ), row["file"]


def test_all_three_outcomes_are_well_represented(rows):
    outcomes = [row["expected_decision"] for row in rows]
    assert 16 <= outcomes.count("approved") <= 22
    assert outcomes.count("rejected") >= 8
    assert outcomes.count("review") >= 8
    codes = {row["expected_reason_code"] for row in rows if row["expected_decision"] == "review"}
    assert {"out_of_scope", "check_failed", "missing_value", "rule_skipped"} <= codes


def test_out_of_scope_wins_over_a_wrong_total(rows):
    row = next(r for r in rows if r["injected_error"] == "out_of_scope_wrong_total")
    assert (row["expected_decision"], row["expected_reason_code"]) == ("review", "out_of_scope")


def test_literal_invalid_vat_id_is_a_missing_value_sent_to_review(readers, rows):
    [row] = [r for r in rows if r["injected_error"] == "vat_id_literal_invalid"]
    assert row["expected_fields"]["supplier_vat_id"] is None
    assert row["expected_decision"] == "review"
    assert "VAT ID: INVALID" in readers[row["file"]].pages[0].extract_text()


def test_files_are_within_the_engine_limits(rows, readers):
    total = 0
    for row in rows:
        size = (DATASET_DIR / row["file"]).stat().st_size
        total += size
        assert size < MAX_FILE_BYTES, row["file"]
        assert len(readers[row["file"]].pages) == row["pages"] <= MAX_PAGES, row["file"]
    assert total < 6 * 1024 * 1024


def test_enough_one_page_invoices_for_the_method_comparison(rows):
    one_page = [row for row in rows if row["one_page"]]
    assert len(one_page) >= 30
    assert {row["kind"] for row in one_page} == {"clean", "scan"}
    assert all(row["pages"] > 1 for row in rows if row["kind"] == "multipage")


def test_scans_have_no_text_layer(rows, readers):
    scans = [row for row in rows if row["kind"] == "scan"]
    assert len(scans) >= 6
    for row in scans:
        text = "".join(page.extract_text() for page in readers[row["file"]].pages)
        assert text.strip() == "", row["file"]


def test_text_pdfs_print_the_vat_id_and_the_synthetic_footer(rows, readers):
    for row in rows:
        if row["kind"] == "scan":
            continue
        pages = [page.extract_text() for page in readers[row["file"]].pages]
        assert all("Synthetic test document - fictional data" in p for p in pages), row["file"]
        vat_id = row["expected_fields"]["supplier_vat_id"]
        if vat_id:
            assert vat_id in re.sub(r"[\s.\-]", "", pages[0]), row["file"]


def test_swiss_invoices_use_chf_and_the_reduced_rates(rows):
    swiss = [row["expected_fields"] for row in rows if row["country_printed"] == "CH"]
    assert {fields["currency"] for fields in swiss} == {"CHF"}
    assert {0.026, 0.038} <= {fields["vat_rate"] for fields in swiss}
