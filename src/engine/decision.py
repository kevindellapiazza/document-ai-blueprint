"""Decision per document: approved, review or rejected, with one reason code.

The engine approves a document on its own only when everything is safe; when in
doubt, the document goes to a person for review, never to approved. The pack
chooses the criteria in the `decision` section of pack.yaml:

    decision:
      required_fields: [...]   # each needs a value and evidence (page and quote)
      reject_rules: [...]      # rules whose failure may reject the document

Checked in this order, first match wins:
1. The extraction failed -> review.
2. A rule said the document is out of the pack's scope (for example a region
   without reference data) -> review. A pack cannot judge a document outside
   its scope, so it never rejects it, even when another check fails.
3. A rule in reject_rules failed and every field it used has a value and
   evidence -> rejected.
4. Any other failed rule, a skipped rule, or a required field without a value
   or without evidence -> review.
5. Otherwise -> approved.

Besides the reasons (free text), every decision has one reason code from a fixed
list, so evaluations and the console can tell "out of scope" from "doubtful"
without parsing text. When several apply, the first one in REASON_CODES wins.
An approved document has the empty code "".
"""

from collections.abc import Iterable
from dataclasses import dataclass

APPROVED = "approved"
REVIEW = "review"
REJECTED = "rejected"

# Reason stored when the model step fails or its answer does not match the schema.
EXTRACTION_FAILED = "AI Extraction Failed"

# Reason codes, in priority order.
CODE_EXTRACTION_FAILED = "extraction_failed"  # no usable answer from the model
CODE_OUT_OF_SCOPE = "out_of_scope"  # the pack does not cover this document
CODE_CHECK_FAILED = "check_failed"  # a rule found something wrong
CODE_RULE_SKIPPED = "rule_skipped"  # a rule could not run on this document
CODE_MISSING_VALUE = "missing_value"  # a required field has no value
CODE_MISSING_EVIDENCE = "missing_evidence"  # a required field has no page or quote
REASON_CODES = (
    CODE_EXTRACTION_FAILED,
    CODE_OUT_OF_SCOPE,
    CODE_CHECK_FAILED,
    CODE_RULE_SKIPPED,
    CODE_MISSING_VALUE,
    CODE_MISSING_EVIDENCE,
)


@dataclass(frozen=True)
class DecisionPolicy:
    """The pack's criteria (see the module docstring)."""

    required_fields: tuple[str, ...]
    reject_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    outcome: str  # APPROVED, REVIEW or REJECTED
    reasons: tuple[str, ...]  # why it was rejected or sent to review; empty when approved
    reason_code: str  # one of REASON_CODES; "" when approved


def decide(
    policy: DecisionPolicy, fields: dict | None, evidence: dict, results: Iterable
) -> Decision:
    """Decide from the extracted fields (None = extraction failed), the evidence
    per field ({field: {"page", "quote"}}) and the rule results."""
    if fields is None:
        return Decision(REVIEW, (EXTRACTION_FAILED,), CODE_EXTRACTION_FAILED)
    results = list(results)
    review = _review_reasons(policy, fields, evidence, results)
    out_of_scope = any(r.outcome == "out_of_scope" for r in results)
    rejected = [
        reason
        for r in results
        if _rejectable(policy, r, fields, evidence)
        for reason in r.reasons
    ]
    if rejected and not out_of_scope:
        return Decision(REJECTED, tuple(rejected), CODE_CHECK_FAILED)
    if review:
        code = min((code for code, _ in review), key=REASON_CODES.index)
        return Decision(REVIEW, tuple(text for _, text in review), code)
    return Decision(APPROVED, (), "")


def is_proven(name: str, fields: dict, evidence: dict) -> bool:
    """The field has a value, a page and a quote."""
    item = evidence.get(name) or {}
    return (
        _has_value(fields.get(name))
        and item.get("page") is not None
        and bool((item.get("quote") or "").strip())
    )


def _has_value(value) -> bool:
    return value is not None and value != ""


def _rejectable(policy: DecisionPolicy, result, fields: dict, evidence: dict) -> bool:
    """A failure is a reason to reject only when the pack allows it for this rule
    and every input of the rule is proven: otherwise the model may have misread."""
    return (
        result.outcome == "failed"
        and result.rule in policy.reject_rules
        and all(is_proven(name, fields, evidence) for name in result.inputs["fields"])
    )


def _review_reasons(
    policy: DecisionPolicy, fields: dict, evidence: dict, results: list
) -> list[tuple[str, str]]:
    """(reason code, reason text) of every reason to send the document to review."""
    reasons = [
        (CODE_OUT_OF_SCOPE, f"{r.rule} out of scope: {'; '.join(r.reasons)}")
        for r in results
        if r.outcome == "out_of_scope"
    ]
    reasons += [
        (CODE_CHECK_FAILED, reason)
        for r in results
        if r.outcome == "failed"
        for reason in r.reasons
    ]
    reasons += [
        (CODE_RULE_SKIPPED, f"{r.rule} skipped: {'; '.join(r.reasons)}")
        for r in results
        if r.outcome == "skipped"
    ]
    for name in policy.required_fields:
        if not _has_value(fields.get(name)):
            reasons.append((CODE_MISSING_VALUE, f"Missing value: {name}"))
        elif not is_proven(name, fields, evidence):
            reasons.append((CODE_MISSING_EVIDENCE, f"Missing evidence: {name}"))
    return reasons
