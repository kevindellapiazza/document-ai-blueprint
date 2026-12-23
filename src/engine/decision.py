"""Decision per document: approved, review or rejected.

The engine approves a document on its own only when everything is safe; when in
doubt, the document goes to a person for review, never to approved. The pack
chooses the criteria in the `decision` section of pack.yaml:

    decision:
      required_fields: [...]   # each needs a value and evidence (page and quote)
      reject_rules: [...]      # rules whose failure may reject the document

Checked in this order, first match wins:
1. The extraction failed -> review.
2. A rule in reject_rules failed and every field it used has a value and
   evidence -> rejected.
3. Any other failed rule, a skipped rule, or a required field without a value
   or without evidence -> review.
4. Otherwise -> approved.
"""

from collections.abc import Iterable
from dataclasses import dataclass

APPROVED = "approved"
REVIEW = "review"
REJECTED = "rejected"

# Reason stored when the model step fails or its answer does not match the schema.
EXTRACTION_FAILED = "AI Extraction Failed"


@dataclass(frozen=True)
class DecisionPolicy:
    """The pack's criteria (see the module docstring)."""

    required_fields: tuple[str, ...]
    reject_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    outcome: str  # APPROVED, REVIEW or REJECTED
    reasons: tuple[str, ...]  # why it was rejected or sent to review; empty when approved


def decide(
    policy: DecisionPolicy, fields: dict | None, evidence: dict, results: Iterable
) -> Decision:
    """Decide from the extracted fields (None = extraction failed), the evidence
    per field ({field: {"page", "quote"}}) and the rule results."""
    if fields is None:
        return Decision(REVIEW, (EXTRACTION_FAILED,))
    results = list(results)
    rejected = [
        reason
        for r in results
        if _rejectable(policy, r, fields, evidence)
        for reason in r.reasons
    ]
    if rejected:
        return Decision(REJECTED, tuple(rejected))
    review = _review_reasons(policy, fields, evidence, results)
    if review:
        return Decision(REVIEW, tuple(review))
    return Decision(APPROVED, ())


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
) -> list[str]:
    reasons = [reason for r in results if r.outcome == "failed" for reason in r.reasons]
    reasons += [
        f"{r.rule} skipped: {'; '.join(r.reasons)}" for r in results if r.outcome == "skipped"
    ]
    for name in policy.required_fields:
        if not _has_value(fields.get(name)):
            reasons.append(f"Missing value: {name}")
        elif not is_proven(name, fields, evidence):
            reasons.append(f"Missing evidence: {name}")
    return reasons
