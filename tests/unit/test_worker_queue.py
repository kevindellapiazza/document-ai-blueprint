"""The worker behind the SQS queue: partial batch response, the S3 test event,
the claim that makes each document run once, transient errors retried through
the queue, and the limits checked before any paid call. Every AWS service is
faked; conditional writes are simulated with the error DynamoDB returns."""

import json

import pytest
from botocore.exceptions import ClientError

from conftest import PACKS_DIR, answer_json, make_pdf, sqs_event

VALID_IT = {
    "supplier_vat_id": "IT01234567890",
    "vat_rate": 0.22,
    "vat_amount": 22.0,
    "net_total": 100.0,
    "total_amount": 122.0,
    "currency": "EUR",
    "country": "IT",
}
OK_RESPONSE = {"batchItemFailures": []}


def s3_record(key="raw/INV-1001.pdf", size=50_000):
    return {"bucket": {"name": "test-invoice-bucket"}, "object": {"key": key, "size": size}}


def message(key="raw/INV-1001.pdf", message_id="m-1"):
    return sqs_event(s3_record(key), message_id=message_id)["Records"][0]


def conditional_failure():
    return ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")


def final_items(fakes):
    items = [c.kwargs["Item"] for c in fakes.table.put_item.call_args_list]
    return [i for i in items if i["state"] == "done"]


def assert_no_paid_call_and_nothing_stored(fakes):
    fakes.textract.detect_document_text.assert_not_called()
    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


@pytest.fixture
def claude_pdf_pipeline(make_pipeline, monkeypatch):
    """The repository pack as shipped (claude_pdf, no page limit of its own)."""
    monkeypatch.setenv("PACKS_DIR", str(PACKS_DIR))
    return make_pipeline()


# --- queue -----------------------------------------------------------------------


def test_s3_test_event_is_skipped(pipeline):
    """S3 sends a test message when the notification is set up."""
    fakes = pipeline.fakes
    event = {"Records": [{"messageId": "m-1", "body": json.dumps(
        {"Service": "Amazon S3", "Event": "s3:TestEvent", "Bucket": "test-invoice-bucket"}
    )}]}

    assert pipeline.handler(event, None) == OK_RESPONSE
    fakes.s3.get_object.assert_not_called()
    assert_no_paid_call_and_nothing_stored(fakes)


def test_one_failed_message_does_not_retry_the_others(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)

    def detect(Document):
        if Document["S3Object"]["Name"] == "raw/b-1/BAD.pdf":
            raise RuntimeError("textract down")
        return {"DocumentMetadata": {"Pages": 1}, "Blocks": []}

    fakes.textract.detect_document_text.side_effect = detect
    event = {"Records": [message("raw/b-1/BAD.pdf", "m-1"), message("raw/b-1/OK.pdf", "m-2")]}

    response = pipeline.handler(event, None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert [i["document_id"] for i in final_items(fakes)] == ["b-1/OK"]


@pytest.mark.parametrize("code", ["ThrottlingException", "ServiceUnavailableException",
                                  "ModelNotReadyException"])
def test_transient_bedrock_error_fails_the_message_for_a_retry(pipeline, code):
    """After botocore's own retries, a transient error goes back to the queue
    (then the dead-letter queue) instead of a failed extraction in review."""
    fakes = pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = ClientError(
        {"Error": {"Code": code}}, "InvokeModel")

    response = pipeline.handler(sqs_event(s3_record()), None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert final_items(fakes) == []


def test_other_bedrock_error_is_a_failed_extraction_in_review(pipeline):
    fakes = pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = ClientError(
        {"Error": {"Code": "ValidationException"}}, "InvokeModel")

    response = pipeline.handler(sqs_event(s3_record()), None)

    assert response == OK_RESPONSE
    [item] = final_items(fakes)
    assert (item["decision"], item["reason"]) == ("review", "AI Extraction Failed")


def test_transient_error_on_the_claude_pdf_path_is_retried(claude_pdf_pipeline):
    fakes = claude_pdf_pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = ClientError(
        {"Error": {"Code": "ThrottlingException"}}, "InvokeModel")

    response = claude_pdf_pipeline.handler(sqs_event(s3_record()), None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert final_items(fakes) == []


# --- claim (idempotency) -----------------------------------------------------------


def test_claim_is_written_before_any_paid_call(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)
    paid_calls_at_claim = []
    fakes.table.put_item.side_effect = lambda **kw: paid_calls_at_claim.append(
        fakes.textract.detect_document_text.call_count + fakes.bedrock.invoke_model.call_count
    )

    pipeline.handler(sqs_event(s3_record()), None)

    claim = fakes.table.put_item.call_args_list[0].kwargs
    assert claim["Item"]["state"] == "processing"
    assert "ConditionExpression" in claim
    assert paid_calls_at_claim[0] == 0


def test_same_message_delivered_twice_is_processed_once(pipeline):
    """SQS can deliver a message more than once; S3 can send two notifications."""
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)
    # First delivery: claim and final record succeed. Second: the claim is refused.
    fakes.table.put_item.side_effect = [None, None, conditional_failure()]

    first = pipeline.handler(sqs_event(s3_record(), message_id="m-1"), None)
    second = pipeline.handler(sqs_event(s3_record(), message_id="m-2"), None)

    assert first == second == OK_RESPONSE
    assert fakes.textract.detect_document_text.call_count == 1
    assert fakes.bedrock.invoke_model.call_count == 1
    assert fakes.s3.upload_fileobj.call_count == 1


def test_result_is_dropped_when_a_newer_file_claimed_the_document(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)
    fakes.table.put_item.side_effect = [None, conditional_failure()]

    response = pipeline.handler(sqs_event(s3_record()), None)

    assert response == OK_RESPONSE
    fakes.s3.upload_fileobj.assert_not_called()
    fakes.http.request.assert_not_called()


# --- limits before any paid call ---------------------------------------------------


def test_document_with_more_pages_than_the_extractor_reads_is_skipped(pipeline, caplog):
    """textract_claude uses the synchronous API, which reads one page."""
    fakes = pipeline.fakes
    fakes.pdf_bytes = make_pdf(2)

    assert pipeline.handler(sqs_event(s3_record()), None) == OK_RESPONSE

    assert "2 pages, more than 1" in caplog.text
    assert_no_paid_call_and_nothing_stored(fakes)


def test_claude_pdf_reads_up_to_the_page_limit(claude_pdf_pipeline):
    fakes = claude_pdf_pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)
    fakes.pdf_bytes = make_pdf(5)

    claude_pdf_pipeline.handler(sqs_event(s3_record()), None)

    assert fakes.bedrock.invoke_model.call_count == 1


def test_document_over_the_page_limit_is_skipped(claude_pdf_pipeline, caplog):
    fakes = claude_pdf_pipeline.fakes
    fakes.pdf_bytes = make_pdf(6)

    assert claude_pdf_pipeline.handler(sqs_event(s3_record()), None) == OK_RESPONSE

    assert "6 pages, more than 5" in caplog.text
    assert_no_paid_call_and_nothing_stored(fakes)


def test_encrypted_or_broken_pdf_is_skipped(claude_pdf_pipeline):
    fakes = claude_pdf_pipeline.fakes
    fakes.pdf_bytes = b"%PDF-1.7 broken"

    assert claude_pdf_pipeline.handler(sqs_event(s3_record()), None) == OK_RESPONSE
    assert_no_paid_call_and_nothing_stored(fakes)


def test_limits_come_from_the_environment(make_pipeline, monkeypatch):
    monkeypatch.setenv("PACKS_DIR", str(PACKS_DIR))
    monkeypatch.setenv("MAX_PAGES", "2")
    monkeypatch.setenv("MAX_FILE_SIZE_MB", "1")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.pdf_bytes = make_pdf(3)

    pipeline.handler(sqs_event(s3_record(size=1024 * 1024 + 1)), None)  # over 1 MB
    fakes.s3.get_object.assert_not_called()
    pipeline.handler(sqs_event(s3_record()), None)  # 3 pages, more than 2

    assert_no_paid_call_and_nothing_stored(fakes)


def test_document_past_the_batch_limit_is_skipped_before_it_is_read(pipeline, caplog):
    fakes = pipeline.fakes
    fakes.listed_keys = [f"raw/b-1/INV-{i:02d}.pdf" for i in range(51)]

    response = pipeline.handler(sqs_event(s3_record("raw/b-1/INV-50.pdf")), None)

    assert response == OK_RESPONSE
    assert "not among the first 50 documents of its batch" in caplog.text
    fakes.s3.list_objects_v2.assert_called_once_with(
        Bucket="test-invoice-bucket", Prefix="raw/b-1/", Delimiter="/", MaxKeys=1000
    )
    fakes.s3.get_object.assert_not_called()
    assert_no_paid_call_and_nothing_stored(fakes)


def test_document_within_the_batch_limit_runs(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)
    fakes.listed_keys = [f"raw/b-1/INV-{i:02d}.pdf" for i in range(51)]

    pipeline.handler(sqs_event(s3_record("raw/b-1/INV-49.pdf")), None)

    assert [i["document_id"] for i in final_items(fakes)] == ["b-1/INV-49"]


# --- which errors are transient ------------------------------------------------------


def test_network_errors_and_throttling_are_transient_others_are_not():
    from botocore.exceptions import EndpointConnectionError, ReadTimeoutError

    from engine.aws import is_transient

    assert is_transient(ReadTimeoutError(endpoint_url="https://bedrock"))
    assert is_transient(EndpointConnectionError(endpoint_url="https://bedrock"))
    assert is_transient(ClientError({"Error": {"Code": "ThrottlingException"}}, "Invoke"))
    assert not is_transient(ClientError({"Error": {"Code": "AccessDeniedException"}}, "Invoke"))
    assert not is_transient(ValueError("bad answer"))
