"""Unit tests for the decision: approved, review or rejected. No AWS call is made."""

import importlib

import pytest

from conftest import PACKS_DIR

FIELDS = {
    "supplier_vat_id": "IT01234567890",
    "vat_rate": 0.22,
    "vat_amount": 22.0,
    "net_total": 100.0,
    "total_amount": 122.0,
    "currency": "EUR",
    "country": "IT",
}


@pytest.fixture
def decision():
    return importlib.import_module("engine.decision")


@pytest.fixture
def pack():
    return importlib.import_module("engine.packs").load_pack("vat_invoice_eu", PACKS_DIR)


def proven(fields=FIELDS):
    return {name: {"page": 1, "quote": f"{name} quote"} for name in fields}


def decide(pack, decision, fields, evidence=None):
    evidence = proven(fields) if evidence is None else evidence
    return decision.decide(pack.decision_policy, fields, evidence, pack.run_rules(fields))


# --- approved ---------------------------------------------------------------------


def test_everything_proven_and_passed_is_approved(pack, decision):
    result = decide(pack, decision, FIELDS)
    assert (result.outcome, result.reasons, result.reason_code) == ("approved", (), "")


# --- rejected ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides, reasons",
    [
        ({"supplier_vat_id": "IT123"}, ("Invalid VAT ID format for IT",)),
        (
            {"vat_rate": 0.19, "vat_amount": 19.0, "total_amount": 119.0},
            ("Invalid VAT rate 0.19 for country IT",),
        ),
        (
            {"vat_amount": 20.0, "total_amount": 120.0},
            ("Math Fail: Net * Rate (22.0) != VAT (20.0)",),
        ),
    ],
)
def test_a_failed_rule_with_proven_inputs_is_rejected(pack, decision, overrides, reasons):
    result = decide(pack, decision, {**FIELDS, **overrides})
    assert (result.outcome, result.reasons) == ("rejected", reasons)
    assert result.reason_code == "check_failed"


def test_rejected_wins_over_review_reasons_on_other_fields(pack, decision):
    evidence = proven()
    evidence["currency"] = {"page": None, "quote": None}
    result = decide(pack, decision, {**FIELDS, "supplier_vat_id": "IT123"}, evidence)
    assert (result.outcome, result.reasons) == ("rejected", ("Invalid VAT ID format for IT",))


# --- review -----------------------------------------------------------------------


def test_failed_extraction_goes_to_review(pack, decision):
    result = decision.decide(pack.decision_policy, None, {}, [])
    assert (result.outcome, result.reasons) == ("review", ("AI Extraction Failed",))
    assert result.reason_code == "extraction_failed"


@pytest.mark.parametrize("missing", [{"page": None, "quote": "22%"},
                                     {"page": 1, "quote": None},
                                     {"page": 1, "quote": ""},
                                     {"page": 1, "quote": "   "}])
def test_failed_rule_without_evidence_on_an_input_goes_to_review(pack, decision, missing):
    """The model may have misread the value, so a person checks it."""
    evidence = proven()
    evidence["vat_rate"] = missing
    fields = {**FIELDS, "vat_rate": 0.19, "vat_amount": 19.0, "total_amount": 119.0}
    result = decide(pack, decision, fields, evidence)
    assert result.outcome == "review"
    assert result.reasons[0] == "Invalid VAT rate 0.19 for country IT"
    assert "Missing evidence: vat_rate" in result.reasons


def test_failed_rule_on_a_missing_value_goes_to_review(pack, decision):
    """Even when the model gave a quote for a field it left empty."""
    result = decide(pack, decision, {**FIELDS, "supplier_vat_id": None})
    assert result.outcome == "review"
    assert result.reasons == (
        "Missing VAT ID",
        "math_consistency skipped: an earlier check failed",
        "Missing value: supplier_vat_id",
    )


def test_failed_rule_not_in_reject_rules_goes_to_review(pack, decision):
    policy = decision.DecisionPolicy(required_fields=tuple(FIELDS), reject_rules=())
    fields = {**FIELDS, "supplier_vat_id": "IT123"}
    result = decision.decide(policy, fields, proven(), pack.run_rules(fields))
    assert result.outcome == "review"
    assert result.reasons[0] == "Invalid VAT ID format for IT"


def test_unsupported_country_goes_to_review_as_out_of_scope(pack, decision):
    """Changed on purpose: the reason was "vat_rate_allowed skipped: ..."."""
    fields = {**FIELDS, "country": "AT", "supplier_vat_id": "ATU12345678"}
    result = decide(pack, decision, fields)
    assert (result.outcome, result.reasons, result.reason_code) == (
        "review",
        ("vat_rate_allowed out of scope: Country code 'AT' not supported",),
        "out_of_scope",
    )


def test_out_of_scope_wins_over_a_rejectable_failure(pack, decision):
    """An Austrian invoice with a wrong total: the pack cannot judge it, so it
    goes to review, not rejected. The failed check is still listed."""
    fields = {**FIELDS, "country": "AT", "supplier_vat_id": "ATU12345678",
              "vat_rate": 0.2, "vat_amount": 20.0, "total_amount": 125.0}
    result = decide(pack, decision, fields)
    assert (result.outcome, result.reason_code) == ("review", "out_of_scope")
    assert result.reasons == (
        "vat_rate_allowed out of scope: Country code 'AT' not supported",
        "Math Fail: Net + VAT (120.0) != Total (125.0)",
        "Math Fail: Total - VAT (105.0) != Net (100.0)",
    )


def test_missing_required_value_goes_to_review(pack, decision):
    result = decide(pack, decision, {**FIELDS, "total_amount": None})
    assert (result.outcome, result.reasons) == (
        "review",
        ("math_consistency skipped: net, VAT rate, VAT or total is missing",
         "Missing value: total_amount"),
    )


@pytest.mark.parametrize("value", [None, ""])
def test_empty_text_value_counts_as_missing(pack, decision, value):
    result = decide(pack, decision, {**FIELDS, "currency": value})
    assert (result.outcome, result.reasons) == ("review", ("Missing value: currency",))


def test_required_field_without_evidence_goes_to_review(pack, decision):
    evidence = proven()
    evidence["currency"] = {"page": None, "quote": None}
    result = decide(pack, decision, FIELDS, evidence)
    assert (result.outcome, result.reasons) == ("review", ("Missing evidence: currency",))


def test_field_that_is_not_required_needs_no_evidence(pack, decision):
    policy = decision.DecisionPolicy(
        required_fields=tuple(f for f in FIELDS if f != "currency"),
        reject_rules=pack.decision_policy.reject_rules,
    )
    evidence = proven()
    del evidence["currency"]
    result = decision.decide(policy, FIELDS, evidence, pack.run_rules(FIELDS))
    assert result.outcome == "approved"


def test_zero_is_a_value(pack, decision):
    """A 0% rate is a real value, not a missing one (here it fails the rate check)."""
    fields = {**FIELDS, "vat_rate": 0.0, "vat_amount": 0.0, "total_amount": 100.0}
    result = decide(pack, decision, fields)
    assert (result.outcome, result.reasons) == (
        "rejected", ("Invalid VAT rate 0.0 for country IT",)
    )


# --- reason codes -----------------------------------------------------------------


def test_reason_codes_are_a_fixed_list_in_priority_order(decision):
    assert decision.REASON_CODES == (
        "extraction_failed", "out_of_scope", "check_failed",
        "rule_skipped", "missing_value", "missing_evidence",
    )


NO_EVIDENCE = {"page": None, "quote": None}
# Field "b" has no evidence and field "a" has no value: both are review reasons.
DOUBTFUL = ({"a": None, "b": 2}, {"b": NO_EVIDENCE})


@pytest.mark.parametrize(
    "outcomes, fields_and_evidence, code",
    [
        # Every cause at once: out of scope comes first.
        (["failed", "skipped", "out_of_scope"], DOUBTFUL, "out_of_scope"),
        # A failed check that cannot reject (no rule is in reject_rules here).
        (["skipped", "failed"], DOUBTFUL, "check_failed"),
        (["skipped"], DOUBTFUL, "rule_skipped"),
        # "b" (no evidence) is listed before "a" (no value): the code follows the
        # priority, not the order of the reasons.
        ([], DOUBTFUL, "missing_value"),
        ([], ({"a": 1, "b": 2}, {"a": {"page": 1, "quote": "1"}, "b": NO_EVIDENCE}),
         "missing_evidence"),
    ],
)
def test_review_reason_code_is_the_first_that_applies(
    decision, outcomes, fields_and_evidence, code
):
    packs = importlib.import_module("engine.packs")
    fields, evidence = fields_and_evidence
    results = [
        packs.RuleResult(f"rule_{i}", outcome, (f"reason {i}",), {"fields": {}, "reference": []})
        for i, outcome in enumerate(outcomes)
    ]
    policy = decision.DecisionPolicy(required_fields=("b", "a"))
    result = decision.decide(policy, fields, evidence, results)
    assert (result.outcome, result.reason_code) == ("review", code)
