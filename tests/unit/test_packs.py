"""Unit tests for the pack loader and the vat_invoice_eu pack. No AWS call is made."""

import importlib
import json
import re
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
    assert [rule.name for rule in pack.rules] == [
        "vat_id_format", "vat_rate_allowed", "math_consistency",
    ]
    assert pack.task.model_alias == "haiku"
    assert pack.task.system == (
        "You are a professional financial auditor. "
        "You output only raw JSON blocks based on the examples provided."
    )
    assert "Tax 8.1%: 16.20" in pack.task.instructions
    assert pack.task.instructions.endswith("</evidence>\n")
    fields_schema = json.loads(
        (PACKS_DIR / "vat_invoice_eu" / "schema.json").read_text(encoding="utf-8")
    )
    # The pack's schema is sent unchanged under "fields", with evidence around it.
    assert pack.task.schema["properties"]["fields"] == fields_schema
    assert pack.task.schema["required"] == ["fields", "evidence"]
    assert pack.task.schema["properties"]["evidence"]["required"] == list(
        fields_schema["properties"]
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
        # Changed on purpose: an unsupported country is skipped (out of scope, so the
        # document goes to review), not a failure that could reject it.
        ({"country": "US", "supplier_vat_id": "US1"}, []),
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
    assert packs.failure_reasons(pack.run_rules({**VALID, **overrides})) == reasons


def test_each_rule_gives_a_result_with_outcome_reasons_and_inputs(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    results = pack.run_rules({**VALID, "vat_rate": 0.19})
    assert results == [
        packs.RuleResult(
            "vat_id_format", "passed", (),
            {"fields": {"supplier_vat_id": "IT01234567890", "country": "IT"},
             "reference": []},
        ),
        packs.RuleResult(
            "vat_rate_allowed", "failed", ("Invalid VAT rate 0.19 for country IT",),
            {"fields": {"country": "IT", "vat_rate": 0.19},
             "reference": ["allowed_vat_rates"]},
        ),
        packs.RuleResult(
            "math_consistency", "skipped", ("an earlier check failed",),
            {"fields": {"net_total": 100.0, "vat_rate": 0.19, "vat_amount": 22.0,
                        "total_amount": 122.0},
             "reference": []},
        ),
    ]


def test_vat_rate_is_skipped_for_a_missing_country(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    rate = pack.run_rules({**VALID, "country": None})[1]
    assert (rate.rule, rate.outcome, rate.reasons) == (
        "vat_rate_allowed", "skipped", ("country is missing",)
    )


def test_vat_rate_is_out_of_scope_for_an_unsupported_country(packs):
    """Changed on purpose: an unsupported country was skipped; it is now out of
    scope, so the decision can tell it apart from a check that could not run."""
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    rate = pack.run_rules({**VALID, "country": "US"})[1]
    assert (rate.rule, rate.outcome, rate.reasons) == (
        "vat_rate_allowed", "out_of_scope", ("Country code 'US' not supported",)
    )


def test_out_of_scope_is_not_a_failure_so_later_rules_still_run(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    fields = {**VALID, "country": "AT", "supplier_vat_id": "ATU12345678",
              "vat_rate": 0.2, "total_amount": 999.0}
    results = pack.run_rules(fields)
    assert [r.outcome for r in results] == ["passed", "out_of_scope", "failed"]
    assert packs.failure_reasons(results) == list(results[2].reasons)


@pytest.mark.parametrize("rate, outcome", [(0.081, "passed"), (0.026, "passed"),
                                           (0.038, "passed"), (0.025, "failed"),
                                           (0.077, "failed")])
def test_swiss_rates_since_2024(packs, rate, outcome):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    result = pack.run_rules({**VALID, "country": "CH", "vat_rate": rate})[1]
    assert result.outcome == outcome


def test_a_rule_can_return_out_of_scope(packs, pack_copy):
    rules_path = pack_copy / "vat_invoice_eu" / "rules.py"
    rules_path.write_text(
        rules_path.read_text(encoding="utf-8")
        + "\n\nRULES['scope'] = {'check': lambda fields, ctx: ctx.out_of_scope('not ours'),"
        " 'fields': []}\n",
        encoding="utf-8",
    )
    edit_manifest(pack_copy, rules=["scope"], decision=None)
    pack = packs.load_pack("vat_invoice_eu", pack_copy)
    assert pack.run_rules(VALID) == [
        packs.RuleResult("scope", "out_of_scope", ("not ours",), {"fields": {}, "reference": []})
    ]


def test_math_is_skipped_with_a_reason_when_a_number_is_missing(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    math = pack.run_rules({**VALID, "total_amount": None})[-1]
    assert (math.outcome, math.reasons) == (
        "skipped", ("net, VAT rate, VAT or total is missing",)
    )


def test_a_rule_sees_only_what_it_declared(packs, pack_copy):
    rules_path = pack_copy / "vat_invoice_eu" / "rules.py"
    rules_path.write_text(
        rules_path.read_text(encoding="utf-8")
        + "\n\ndef peek(fields, ctx):\n"
        "    return [f'{sorted(fields)} {sorted(ctx.reference)}']\n\n"
        "RULES['peek'] = {'check': peek, 'fields': ['currency']}\n",
        encoding="utf-8",
    )
    edit_manifest(pack_copy, rules=["peek"], decision=None)
    pack = packs.load_pack("vat_invoice_eu", pack_copy)
    assert pack.run_rules(VALID)[0].reasons == ("['currency'] []",)


def test_a_rule_with_a_wrong_return_value_is_reported(packs, pack_copy):
    rules_path = pack_copy / "vat_invoice_eu" / "rules.py"
    rules_path.write_text(
        rules_path.read_text(encoding="utf-8")
        + "\n\nRULES['bad'] = {'check': lambda fields, ctx: 'oops', 'fields': []}\n",
        encoding="utf-8",
    )
    edit_manifest(pack_copy, rules=["bad"], decision=None)
    pack = packs.load_pack("vat_invoice_eu", pack_copy)
    with pytest.raises(packs.PackError, match="rule 'bad' must return a list of reasons"):
        pack.run_rules(VALID)


def test_normalize_maps_che_to_ch_without_changing_the_input(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    fields = {**VALID, "country": "che"}
    assert pack.normalize(fields)["country"] == "CH"
    assert fields["country"] == "che"
    assert pack.normalize(VALID) == VALID


def evidence_for(fields, page=1):
    return {name: {"page": page, "quote": f"{name} quote"} for name in fields}


def test_read_answer_validates_fields_with_the_pack_schema(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    answer = {"fields": {**VALID, "vat_amount": 22}, "evidence": evidence_for(VALID)}
    fields, _ = pack.read_answer(answer)
    assert fields == {**VALID, "vat_amount": 22.0}
    with pytest.raises(ValueError, match="vat_rate"):
        pack.read_answer({"fields": {**VALID, "vat_rate": "0.22"},
                          "evidence": evidence_for(VALID)})


def test_read_answer_gives_evidence_with_the_final_values(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    evidence = evidence_for(VALID)
    evidence["country"] = {"page": 2, "quote": "CHE-999.888.777 MWST"}
    evidence["currency"] = {"page": 0, "quote": ""}  # not in the document
    evidence["vat_rate"] = {"page": -1, "quote": "22%"}
    fields, result = pack.read_answer(
        {"fields": {**VALID, "country": "CHE"}, "evidence": evidence}
    )
    assert result["country"] == {"value": "CH", "page": 2, "quote": "CHE-999.888.777 MWST"}
    assert result["currency"] == {"value": "EUR", "page": None, "quote": None}
    assert result["vat_rate"] == {"value": 0.22, "page": None, "quote": "22%"}
    assert set(result) == set(fields)


def test_long_quotes_are_cut(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    evidence = evidence_for(VALID)
    evidence["currency"] = {"page": 1, "quote": "x" * 500}
    _, result = pack.read_answer({"fields": VALID, "evidence": evidence})
    assert result["currency"]["quote"] == "x" * 200


@pytest.mark.parametrize(
    "answer",
    [
        VALID,  # fields without the evidence wrapper
        {"fields": VALID},
        {"fields": VALID, "evidence": {"country": {"page": 1, "quote": "IT"}}},
        {"fields": VALID, "evidence": evidence_for(VALID, page="1")},
        {"fields": VALID, "evidence": evidence_for(VALID, page=None)},  # 0 means "not found"
    ],
)
def test_answer_without_valid_evidence_is_rejected(packs, answer):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    with pytest.raises(ValueError, match="answer does not match the schema"):
        pack.read_answer(answer)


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
        ({"decision": ["vat_rate"]}, "decision must be a mapping"),
        ({"decision": {"thresholds": 1}}, "decision has unknown keys ['thresholds']"),
        ({"decision": {"required_fields": "vat_rate"}},
         "decision: required_fields must be a list of names"),
        ({"decision": {"required_fields": ["iban"]}},
         "decision: required_fields ['iban'] are not in schema.json"),
        ({"decision": {"reject_rules": ["no_such_rule"]}},
         "decision: reject_rules ['no_such_rule'] are not in the rules list"),
        ({"rules": ["vat_id_format"]},
         "decision: reject_rules ['vat_rate_allowed', 'math_consistency'] are not in"),
        ({"summary_columns": "country"}, "summary_columns must be a list of names"),
        ({"summary_columns": ["iban"]}, "summary_columns: 'iban' is not in schema.json"),
        ({"summary_columns": ["country", "country"]}, "summary_columns has duplicate names"),
    ],
)
def test_broken_manifest_is_rejected(packs, pack_copy, changes, message):
    edit_manifest(pack_copy, **changes)
    with pytest.raises(packs.PackError) as err:
        packs.load_pack("vat_invoice_eu", pack_copy)
    assert message in str(err.value)
    assert "pack 'vat_invoice_eu'" in str(err.value)


def test_vat_pack_decision_criteria(packs):
    policy = packs.load_pack("vat_invoice_eu", PACKS_DIR).decision_policy
    assert policy.required_fields == tuple(VALID)
    assert policy.reject_rules == ("vat_id_format", "vat_rate_allowed", "math_consistency")


def test_without_a_decision_section_every_field_is_required_and_nothing_rejects(
    packs, pack_copy
):
    edit_manifest(pack_copy, decision=None)
    policy = packs.load_pack("vat_invoice_eu", pack_copy).decision_policy
    assert set(policy.required_fields) == set(VALID)
    assert policy.reject_rules == ()


def test_decision_section_may_list_only_some_criteria(packs, pack_copy):
    edit_manifest(pack_copy, decision={"reject_rules": ["math_consistency"]})
    policy = packs.load_pack("vat_invoice_eu", pack_copy).decision_policy
    assert set(policy.required_fields) == set(VALID)
    assert policy.reject_rules == ("math_consistency",)


def test_vat_pack_summary_columns(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    assert pack.summary_columns == (
        ("country", "string"), ("total_amount", "number"), ("currency", "string"),
    )


def test_without_summary_columns_the_record_has_only_the_fields_json(packs, pack_copy):
    edit_manifest(pack_copy, summary_columns=None)
    assert packs.load_pack("vat_invoice_eu", pack_copy).summary_columns == ()


def test_summary_column_must_be_a_scalar_field(packs, pack_copy):
    schema_path = pack_copy / "vat_invoice_eu" / "schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["lines"] = {"type": "array", "items": {"type": "string"}}
    schema["required"].append("lines")
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    edit_manifest(pack_copy, summary_columns=["lines"])

    with pytest.raises(packs.PackError, match="'lines' must be a string, number, integer or"):
        packs.load_pack("vat_invoice_eu", pack_copy)


def test_summary_column_cannot_reuse_a_record_column_name(packs, pack_copy):
    schema_path = pack_copy / "vat_invoice_eu" / "schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["decision"] = {"type": "string"}
    schema["required"].append("decision")
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    edit_manifest(pack_copy, summary_columns=["decision"])

    with pytest.raises(packs.PackError, match="'decision' is a reserved record column name"):
        packs.load_pack("vat_invoice_eu", pack_copy)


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


def replace_in_rules(root, old, new):
    path = root / "vat_invoice_eu" / "rules.py"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize(
    "old, new, message",
    [
        ('"reference": ["allowed_vat_rates"]', '"reference": ["rates"]',
         "rule 'vat_rate_allowed' in rules.py: reference tables ['rates'] are not in pack.yaml"),
        ('"fields": ["country", "vat_rate"]', '"fields": ["country", "rate"]',
         "rule 'vat_rate_allowed' in rules.py: fields ['rate'] are not in schema.json"),
        ('"fields": ["country", "vat_rate"],', '',
         "rule 'vat_rate_allowed' in rules.py: fields must be a list of names"),
        ('"check": vat_id_format,', '"check": vat_id_format, "doc": "x",',
         "rule 'vat_id_format' in rules.py: unknown keys ['doc']"),
        ('"vat_id_format": {', '"vat_id_format": vat_id_format, "old": {',
         "rule 'vat_id_format' in rules.py: expected"),
    ],
)
def test_broken_rule_declaration_is_rejected(packs, pack_copy, old, new, message):
    replace_in_rules(pack_copy, old, new)
    with pytest.raises(packs.PackError) as err:
        packs.load_pack("vat_invoice_eu", pack_copy)
    assert message in str(err.value)


def test_schema_above_the_structured_output_limits_is_rejected_at_load(packs, pack_copy):
    schema_path = pack_copy / "vat_invoice_eu" / "schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    for i in range(10):
        schema["properties"][f"extra_{i}"] = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    with pytest.raises(packs.PackError) as err:
        packs.load_pack("vat_invoice_eu", pack_copy)
    message = str(err.value)
    assert "pack 'vat_invoice_eu': schema.json has 17 values with alternative types" in message
    assert "$.supplier_vat_id" in message and "$.extra_9" in message


def test_shipped_schema_with_evidence_has_no_extra_alternative_types(packs):
    pack = packs.load_pack("vat_invoice_eu", PACKS_DIR)
    assert json.dumps(pack.task.schema).count('"anyOf"') == 7  # the pack's nullable fields


def test_reference_table_dropped_from_the_manifest_is_rejected_at_load(packs, pack_copy):
    edit_manifest(pack_copy, reference=None)
    with pytest.raises(packs.PackError, match=r"reference tables \['allowed_vat_rates'\]"):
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


def test_engine_code_has_no_invoice_field_names():
    """Everything invoice-specific lives in the pack: the engine (worker, store,
    record, costs, ...) never names an invoice field."""
    pack_fields = json.loads(
        (PACKS_DIR / "vat_invoice_eu" / "schema.json").read_text(encoding="utf-8")
    )["properties"]
    engine_dir = PACKS_DIR.parent / "src" / "engine"
    for path in engine_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for name in [*pack_fields, "invoice"]:
            # At the start of a word (an "invoices" or "invoice_id" still counts).
            assert not re.search(rf"\b{re.escape(name)}", text), f"{path.name} mentions {name!r}"
