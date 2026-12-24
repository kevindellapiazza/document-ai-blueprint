"""Alert Lambda: one email per document that needs a person.

Triggered by the DynamoDB stream of the results table when the worker stores
a result whose decision is "review" (to check) or "rejected": the record goes
from state "processing" (the worker's claim) to a decision. Approved documents
get no email (Slack only). No email either when a person changes a decision
later (the record was no longer "processing") or when DynamoDB deletes an
expired record. The email carries the document ID, batch, pack, decision and the
reasons. A reason may contain an extracted value (for example a VAT rate); the
email never contains evidence quotes or text from the document, and nothing
from the record is logged.
"""

import json
import logging
import os
from functools import cache

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

REVIEW = "review"
REJECTED = "rejected"
PROCESSING = "processing"  # state of the worker's claim, before the result


@cache
def _ses():
    return boto3.client("ses")


def _text(image: dict, name: str, default: str = "") -> str:
    """A string attribute of a DynamoDB stream image."""
    return image.get(name, {}).get("S", default)


def _reasons(image: dict) -> list[str]:
    reason = _text(image, "reason")
    return [r for r in reason.split("; ") if r] if reason else []


def _failed_checks(image: dict) -> list[str]:
    """'rule: reason' for each failed check, from the checks column (JSON text)."""
    try:
        checks = json.loads(_text(image, "checks", "[]"))
    except json.JSONDecodeError:
        return []
    return [
        f"{c['rule']}: {'; '.join(c.get('reasons') or [])}".removesuffix(": ")
        for c in checks
        if isinstance(c, dict) and c.get("outcome") == "failed" and "rule" in c
    ]


def build_email(image: dict) -> tuple[str, str] | None:
    """(subject, body) for a new record, or None when no email is needed."""
    decision = _text(image, "decision")
    if decision not in (REVIEW, REJECTED):
        return None
    document_id = _text(image, "document_id", "unknown document")
    header = (
        f"Document: {document_id}\n"
        f"Batch: {_text(image, 'batch_id', '-')}\n"
        f"Pack: {_text(image, 'pack', '-')}\n"
    )
    if decision == REVIEW:
        lines = _reasons(image) or ["No reason recorded."]
        subject = f"To check: {document_id}"
        body = (
            f"{header}Decision: to check (review)\n\n"
            "A person needs to look at this document before it is approved:\n"
            + "".join(f"- {line}\n" for line in lines)
            + "\nOpen it in the review page of the console to compare the fields "
            "with the document.\n"
        )
    else:
        lines = _failed_checks(image) or _reasons(image) or ["No reason recorded."]
        subject = f"Rejected: {document_id}"
        body = (
            f"{header}Decision: rejected\n\n"
            "These checks failed on values found in the document:\n"
            + "".join(f"- {line}\n" for line in lines)
        )
    return subject, body


def is_new_result(record: dict) -> bool:
    """True when the stream record is the worker storing a result: a claim in
    "processing" replaced by a record with a decision (or, for records written
    without a claim, a new record). False for later changes and deletions."""
    event_name = record.get("eventName")
    if event_name == "INSERT":
        return True
    if event_name != "MODIFY":
        return False  # REMOVE: expired (TTL) or deleted record
    old = record.get("dynamodb", {}).get("OldImage") or {}
    return _text(old, "state") == PROCESSING and not _text(old, "decision")


def lambda_handler(event, context):
    records = event.get("Records", [])
    for record in records:
        if not is_new_result(record):
            continue
        image = record.get("dynamodb", {}).get("NewImage") or {}
        # One bad record must not fail the batch: the stream would retry it and
        # hold back the alerts after it.
        try:
            email = build_email(image)
            if email is None:
                continue
            subject, body = email
            response = _ses().send_email(
                Source=os.environ["ALERT_EMAIL_FROM"],
                Destination={"ToAddresses": [os.environ["ALERT_EMAIL_TO"]]},
                Message={"Subject": {"Data": subject}, "Body": {"Text": {"Data": body}}},
            )
            # Metadata only in the logs.
            logger.info("Alert email sent (%s): %s", _text(image, "decision"),
                        response["MessageId"])
        except Exception as e:
            logger.error("Alert email failed for record %s: %s", record.get("eventID"), e)
    return {"statusCode": 200, "body": json.dumps("Alerts processed")}
