"""Unit tests for the pack loader and the vat_invoice_eu pack. No AWS call is made."""

import importlib
import json
import shutil

import pytest
import yaml

from conftest import PACKS_DIR


@pytest.fixture
def packs():
    return importlib.import_module("engine.packs")


@pytest.fixture
def pack_copy(tmp_path):
    """A writable copy of the vat_invoice_eu pack, to break on purpose."""
    root = tmp_path / "packs"
    shutil.copytree(PACKS_DIR / "vat_invoice_eu", root / "vat_invoice_eu",
                    ignore=shutil.ignore_patterns("__pycache__"))
    return root


def edit_manifest(root, **changes):
    path = root / "vat_invoice_eu" / "pack.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


# --- the shipped pack ---------------------------------------------------------------


def test_vat_invoice_eu_loads_with_its_choices(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)

    assert pack.extractor == "claude_pdf"
    assert pack.model_alias == "haiku"
    assert pack.preprocessing == ()
    assert [name for name, _ in pack.rules] == [
        "vat_id_format", "vat_rate_allowed", "math_consistency",
    ]
    assert pack.task.model_alias == "haiku"
    assert pack.task.system == (
        "You are a professional financial auditor. "
        "You output only raw JSON blocks based on the examples provided."
    )
    assert "Tax 8.1%: 16.20" in pack.task.instructions
    assert pack.task.schema == json.loads(
        (PACKS_DIR / "vat_invoice_eu" / "schema.json").read_text(encoding="utf-8")
    )
    assert {"country": "CH", "rate": "0.081"} in pack.reference["allowed_vat_rates"]


def test_packs_dir_comes_from_the_environment(packs, monkeypatch, pack_copy):
    monkeypatch.setenv("PACKS_DIR", str(pack_copy))
    assert packs.load_pack("vat_invoice_eu").path == pack_copy / "vat_invoice_eu"
    monkeypatch.delenv("PACKS_DIR")
    assert packs.packs_dir() == PACKS_DIR


VALID = {
    "supplier_vat_id": "IT01234567890",
    "vat_rate": 0.22,
    "vat_amount": 22.0,
    "net_total": 100.0,
    "total_amount": 122.0,
    "currency": "EUR",
    "country": "IT",
}


@pytest.mark.parametrize(
    "overrides, reasons",
    [
        ({}, []),
        ({"supplier_vat_id": None}, ["Missing VAT ID"]),
        ({"supplier_vat_id": "IT1"}, ["Invalid VAT ID format for IT"]),
        ({"country": "US", "supplier_vat_id": "US1"}, ["Country code 'US' not supported"]),
        ({"vat_rate": 0.19}, ["Invalid VAT rate 0.19 for country IT"]),
        ({"supplier_vat_id": "IT1", "total_amount": 1.0}, ["Invalid VAT ID format for IT"]),
        ({"total_amount": None}, []),
        ({"total_amount": 122.04, "vat_amount": 22.04}, []),
        (
            {"vat_amount": 20.0, "total_amount": 125.0},
            [
                "Math Fail: Net * Rate (22.0) != VAT (20.0)",
                "Math Fail: Net + VAT (120.0) != Total (125.0)",
                "Math Fail: Total - VAT (105.0) != Net (100.0)",
            ],
        ),
    ],
)
def test_vat_rules_give_the_v3_reasons(packs, overrides, reasons):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    assert pack.run_rules({**VALID, **overrides}) == reasons


def test_normalize_maps_che_to_ch_without_changing_the_input(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    fields = {**VALID, "country": "che"}
    assert pack.normalize(fields)["country"] == "CH"
    assert fields["country"] == "che"
    assert pack.normalize(VALID) == VALID


def test_validate_fields_uses_the_pack_schema(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    assert pack.validate_fields({**VALID, "vat_amount": 22}) == {**VALID, "vat_amount": 22.0}
    with pytest.raises(ValueError, match="vat_rate"):
        pack.validate_fields({**VALID, "vat_rate": "0.22"})


# --- broken packs: clear message at load time -----------------------------------------


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"extractor": "bda"}, "extractor must be one of"),
        ({"extractor": None}, "pack.yaml is missing ['extractor']"),
        ({"rules": None}, "pack.yaml is missing ['rules']"),
        ({"name": "other"}, "does not match the folder name"),
        ({"thresholds": {"a": 1}}, "unknown keys ['thresholds']"),
        ({"model_alias": ""}, "model_alias must be a non-empty string"),
        ({"rules": ["vat_id_format", "no_such_rule"]}, "['no_such_rule'] are listed"),
        ({"preprocessing": ["deskew"]}, "unknown preprocessing steps ['deskew']"),
        ({"schema": "missing.json"}, "file 'missing.json' not found"),
        ({"prompt": "../../outside.md"}, "must be inside the pack folder"),
        ({"reference": {"rates": "reference/none.csv"}}, "file 'reference/none.csv'"),
    ],
)
def test_broken_manifest_is_rejected(packs, pack_copy, changes, message):
    edit_manifest(pack_copy, **changes)
    with pytest.raises(packs.PackError) as err:
        packs.load_pack("vat_invoice_eu", pack_copy)
    assert message in str(err.value)
    assert "pack 'vat_invoice_eu'" in str(err.value)


def test_unsupported_schema_is_rejected_at_load(packs, pack_copy):
    schema_path = pack_copy / "vat_invoice_eu" / "schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["vat_rate"] = {"type": "number", "minimum": 0}
    schema_path.write_text(json.dumps(schema), encoding="utf-8")

    with pytest.raises(packs.PackError, match=r"\$\.vat_rate: keywords \['minimum'\]"):
        packs.load_pack("vat_invoice_eu", pack_copy)


def test_invalid_json_schema_file_is_rejected(packs, pack_copy):
    (pack_copy / "vat_invoice_eu" / "schema.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(packs.PackError, match="schema.json is not valid JSON"):
        packs.load_pack("vat_invoice_eu", pack_copy)


def test_invalid_yaml_is_rejected(packs, pack_copy):
    (pack_copy / "vat_invoice_eu" / "pack.yaml").write_text("name: [unclosed", encoding="utf-8")
    with pytest.raises(packs.PackError, match="pack.yaml is not valid YAML"):
        packs.load_pack("vat_invoice_eu", pack_copy)


def test_rules_file_that_fails_to_import_is_rejected(packs, pack_copy):
    (pack_copy / "vat_invoice_eu" / "rules.py").write_text("RULES = {\n", encoding="utf-8")
    with pytest.raises(packs.PackError, match="rules.py could not be loaded: SyntaxError"):
        packs.load_pack("vat_invoice_eu", pack_copy)


def test_missing_rules_file_is_rejected(packs, pack_copy):
    (pack_copy / "vat_invoice_eu" / "rules.py").unlink()
    with pytest.raises(packs.PackError, match="rules.py is missing"):
        packs.load_pack("vat_invoice_eu", pack_copy)


def test_empty_reference_table_is_rejected(packs, pack_copy):
    csv_path = pack_copy / "vat_invoice_eu" / "reference" / "allowed-vat-rates.csv"
    csv_path.write_text("country,rate\n", encoding="utf-8")
    with pytest.raises(packs.PackError, match="has no rows"):
        packs.load_pack("vat_invoice_eu", pack_copy)


@pytest.mark.parametrize("name", ["", "../etc", "Vat", "a-b", None])
def test_invalid_pack_name_is_rejected(packs, name):
    with pytest.raises(packs.PackError, match="invalid pack name"):
        packs.load_pack(name, PACKS_DIR)


def test_missing_pack_is_rejected(packs):
    with pytest.raises(packs.PackError, match="pack.yaml not found|not found"):
        packs.load_pack("no_such_pack", PACKS_DIR)
