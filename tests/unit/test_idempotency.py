"""The claim that makes each document run once (conditional writes are faked:
the condition strings are checked here, their effect in a real deploy)."""

from unittest import mock

import pytest
from botocore.exceptions import ClientError

from engine import idempotency

ITEM = {"document_id": "b-1/INV-1", "batch_id": "b-1", "source_key": "raw/b-1/INV-1.pdf",
        "content_hash": "abc", "expires_at": 2000}


def conditional_failure():
    return ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")


def test_content_hash_is_sha256_of_the_file():
    assert idempotency.content_hash(b"abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_claim_writes_processing_state_with_expiry_and_the_condition():
    table = mock.Mock()

    assert idempotency.claim(table, ITEM, now=1000) is True

    kwargs = table.put_item.call_args.kwargs
    assert kwargs["Item"] == {**ITEM, "state": "processing", "claimed_at": 1000}
    assert kwargs["Item"]["expires_at"] == 2000  # expiry from the start
    assert kwargs["ConditionExpression"] == (
        "attribute_not_exists(document_id) OR attribute_not_exists(content_hash)"
        " OR content_hash <> :hash OR (#state = :processing AND claimed_at < :stale_before)"
    )
    assert kwargs["ExpressionAttributeNames"] == {"#state": "state"}
    assert kwargs["ExpressionAttributeValues"] == {
        ":hash": "abc", ":processing": "processing", ":stale_before": 700,
    }


def test_claim_is_stale_after_300_seconds():
    assert idempotency.STALE_AFTER_SECONDS == 300


def test_claim_refused_when_condition_fails():
    table = mock.Mock()
    table.put_item.side_effect = conditional_failure()

    assert idempotency.claim(table, ITEM, now=1000) is False


def test_other_dynamodb_errors_are_raised():
    table = mock.Mock()
    table.put_item.side_effect = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem")

    with pytest.raises(ClientError):
        idempotency.claim(table, ITEM, now=1000)


def test_final_record_replaces_the_claim_only_with_the_same_hash():
    table = mock.Mock()

    assert idempotency.save_final(table, {**ITEM, "decision": "approved"}) is True

    kwargs = table.put_item.call_args.kwargs
    assert kwargs["Item"]["state"] == "done"
    assert kwargs["ConditionExpression"] == "content_hash = :hash"
    assert kwargs["ExpressionAttributeValues"] == {":hash": "abc"}


def test_final_record_dropped_when_a_newer_file_claimed_the_document():
    table = mock.Mock()
    table.put_item.side_effect = conditional_failure()

    assert idempotency.save_final(table, ITEM) is False
