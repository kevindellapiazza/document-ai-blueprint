"""Alert Lambda: one email for each new document to check or rejected, none for
approved ones; never evidence quotes or document text. SES is faked."""

import importlib
import json
from unittest import mock

import pytest

CHECKS_REJECTED = json.dumps([
    {"rule": "vat_id_format", "outcome": "passed", "reasons": [], "inputs": {}},
    {"rule": "vat_rate_allowed", "outcome": "failed",
     "reasons": ["Invalid VAT rate 0.19 for country IT"], "inputs": {}},
    {"rule": "math_consistency", "outcome": "skipped",
     "reasons": ["an earlier check failed"], "inputs": {}},
])


def image(decision, reason, checks="[]"):
    """A DynamoDB stream NewImage of a v3 record, with document text in it."""
    return {
        "document_id": {"S": "b-1/INV-1001"},
        "batch_id": {"S": "b-1"},
        "pack": {"S": "vat_invoice_eu"},
        "decision": {"S": decision},
        "status": {"S": "PASS" if decision == "approved" else "FAIL"},
        "reason": {"S": reason},
        "checks": {"S": checks},
        "evidence": {"S": json.dumps({"vat_rate": {"page": 1, "quote": "SECRET-QUOTE 19%"}})},
        "ocr_text": {"S": "SECRET-OCR-TEXT of the invoice"},
        "fields": {"S": json.dumps({"vat_rate": 0.19})},
    }


def stream_event(*images, event_name="INSERT", old_image=None):
    def change(img):
        change = {"NewImage": img}
        if old_image is not None:
            change["OldImage"] = old_image
        return change

    return {"Records": [
        {"eventID": f"e{i}", "eventName": event_name, "dynamodb": change(img)}
        for i, img in enumerate(images)
    ]}


# The worker's claim, replaced by the result (see engine.idempotency).
CLAIM_IMAGE = {
    "document_id": {"S": "b-1/INV-1001"},
    "state": {"S": "processing"},
    "content_hash": {"S": "abc"},
}


@pytest.fixture
def alert(monkeypatch):
    monkeypatch.setenv("ALERT_EMAIL_FROM", "alerts@example.com")
    monkeypatch.setenv("ALERT_EMAIL_TO", "finance@example.com")
    module = importlib.import_module("alert.app")
    ses = mock.Mock(name="ses")
    ses.send_email.return_value = {"MessageId": "m-1"}
    monkeypatch.setattr(module, "_ses", lambda: ses)
    module.ses_fake = ses
    return module


def sent(alert):
    return [
        (c.kwargs["Message"]["Subject"]["Data"], c.kwargs["Message"]["Body"]["Text"]["Data"])
        for c in alert.ses_fake.send_email.call_args_list
    ]


def test_review_email_says_to_check_with_the_reasons(alert):
    reason = "Missing value: currency; math_consistency skipped: an earlier check failed"

    alert.lambda_handler(stream_event(image("review", reason)), None)

    [(subject, body)] = sent(alert)
    assert subject == "To check: b-1/INV-1001"
    assert body == (
        "Document: b-1/INV-1001\n"
        "Batch: b-1\n"
        "Pack: vat_invoice_eu\n"
        "Decision: to check (review)\n\n"
        "A person needs to look at this document before it is approved:\n"
        "- Missing value: currency\n"
        "- math_consistency skipped: an earlier check failed\n"
        "\nOpen it in the review page of the console to compare the fields "
        "with the document.\n"
    )
    kwargs = alert.ses_fake.send_email.call_args.kwargs
    assert kwargs["Source"] == "alerts@example.com"
    assert kwargs["Destination"] == {"ToAddresses": ["finance@example.com"]}


def test_rejected_email_lists_the_failed_checks(alert):
    event = stream_event(image("rejected", "Invalid VAT rate 0.19 for country IT",
                               CHECKS_REJECTED))

    alert.lambda_handler(event, None)

    [(subject, body)] = sent(alert)
    assert subject == "Rejected: b-1/INV-1001"
    assert body == (
        "Document: b-1/INV-1001\n"
        "Batch: b-1\n"
        "Pack: vat_invoice_eu\n"
        "Decision: rejected\n\n"
        "These checks failed on values found in the document:\n"
        "- vat_rate_allowed: Invalid VAT rate 0.19 for country IT\n"
    )


def test_approved_document_gets_no_email(alert):
    alert.lambda_handler(stream_event(image("approved", "Passed")), None)
    alert.ses_fake.send_email.assert_not_called()


@pytest.mark.parametrize("decision", ["review", "rejected"])
def test_result_stored_over_the_claim_sends_an_email(alert, decision):
    """The worker's final write replaces its claim: a MODIFY from "processing"."""
    event = stream_event(image(decision, "x", CHECKS_REJECTED), event_name="MODIFY",
                         old_image=CLAIM_IMAGE)

    alert.lambda_handler(event, None)

    assert alert.ses_fake.send_email.call_count == 1


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_person_changing_a_decision_in_the_console_sends_nothing(alert, decision):
    """The record was already done: a person approves or rejects it later."""
    old = {**image("review", "x"), "state": {"S": "done"}}
    event = stream_event(image(decision, "x", CHECKS_REJECTED), event_name="MODIFY",
                         old_image=old)

    alert.lambda_handler(event, None)

    alert.ses_fake.send_email.assert_not_called()


def test_modify_without_old_image_sends_nothing(alert):
    alert.lambda_handler(stream_event(image("review", "x"), event_name="MODIFY"), None)
    alert.ses_fake.send_email.assert_not_called()


def test_record_deleted_by_ttl_sends_nothing(alert):
    """DynamoDB deletes an expired record: a REMOVE event with the old image."""
    old = {**image("review", "x"), "state": {"S": "done"}}
    event = {"Records": [{
        "eventID": "e0", "eventName": "REMOVE",
        "userIdentity": {"type": "Service", "principalId": "dynamodb.amazonaws.com"},
        "dynamodb": {"OldImage": old},
    }]}

    alert.lambda_handler(event, None)

    alert.ses_fake.send_email.assert_not_called()


def test_new_claim_over_a_done_record_sends_nothing(alert):
    """A replaced file in the same batch: the new claim has no decision yet."""
    old = {**image("review", "x"), "state": {"S": "done"}}
    event = stream_event(CLAIM_IMAGE, event_name="MODIFY", old_image=old)

    alert.lambda_handler(event, None)

    alert.ses_fake.send_email.assert_not_called()


@pytest.mark.parametrize("decision", ["review", "rejected"])
def test_email_never_contains_quotes_or_document_text(alert, decision):
    alert.lambda_handler(stream_event(image(decision, "Some reason", CHECKS_REJECTED)), None)

    [(subject, body)] = sent(alert)
    for secret in ("SECRET-QUOTE", "SECRET-OCR-TEXT"):
        assert secret not in subject and secret not in body


def test_nothing_from_the_record_is_logged(alert, caplog):
    caplog.set_level("DEBUG")
    alert.lambda_handler(stream_event(image("rejected", "Invalid VAT rate 0.19 for country IT",
                                            CHECKS_REJECTED)), None)
    assert "SECRET" not in caplog.text
    assert "0.19" not in caplog.text
    assert "Alert email sent (rejected): m-1" in caplog.text


def test_ses_error_is_logged_and_the_next_record_still_sent(alert, caplog):
    alert.ses_fake.send_email.side_effect = [RuntimeError("ses down"), {"MessageId": "m-2"}]

    alert.lambda_handler(stream_event(image("review", "a"), image("rejected", "b")), None)

    assert alert.ses_fake.send_email.call_count == 2
    assert "Alert email failed for record e0: ses down" in caplog.text


def test_rejected_without_checks_falls_back_to_the_reason(alert):
    alert.lambda_handler(stream_event(image("rejected", "Some failed rule")), None)
    [(_, body)] = sent(alert)
    assert body.endswith("- Some failed rule\n")


def test_malformed_record_is_logged_and_does_not_stop_the_others(alert, caplog):
    bad = image("rejected", "x", checks=json.dumps([{"rule": "r", "outcome": "failed",
                                                     "reasons": [1, 2]}]))

    alert.lambda_handler(stream_event(bad, image("review", "a")), None)

    assert alert.ses_fake.send_email.call_count == 1
    assert "Alert email failed for record e0" in caplog.text
