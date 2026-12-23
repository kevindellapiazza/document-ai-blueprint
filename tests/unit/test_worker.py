"""Characterization tests for the extraction Lambda handler.

They record what the pipeline does today for a given OCR text and a given
model answer: status, reasons, the stored record, the Parquet row, the Slack
message and the Bedrock request. A restructure must keep every one of them green.

They run the vat_invoice_eu pack with the "textract_claude" extractor (set in
conftest). Changed on purpose since v3, and said so in the tests concerned: the
Bedrock request (LLM gateway, structured outputs, model alias "haiku", prompt
from the pack), how malformed model answers are handled (strict schema
validation), a few legacy quirks (dash in Swiss VAT IDs, ".PDF" in the
invoice ID), the VAT rates table, which now ships with the pack instead of
being read from S3, and the record format (version 2): a decision (approved,
review or rejected) with rule results and evidence, an expiry time, and no text
from the document in Parquet. PASS/FAIL is kept, derived from the decision:
only an approved document is PASS. The pack's own extractor ("claude_pdf") is covered in
test_worker_claude_pdf.py.
"""

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from conftest import ENV, EXPECTED_EXPIRES_AT, FIXED_TIMESTAMP, answer_json, evidence_json

GOLDEN_DIR = Path(__file__).resolve().parents[1] / "golden"
TWO_MB = 2 * 1024 * 1024
# The "haiku" alias of config/models.yaml, through the EU inference profile.
HAIKU_PROFILE_ID = "eu.anthropic.claude-haiku-5-5"

VALID_IT = {
    "supplier_vat_id": "IT01234567890",
    "vat_rate": 0.22,
    "vat_amount": 22.0,
    "net_total": 100.0,
    "total_amount": 122.0,
    "currency": "EUR",
    "country": "IT",
}


def s3_event(key="raw/INV-1001.pdf", size=50_000, bucket="test-invoice-bucket"):
    return {
        "Records": [
            {"s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": size}}}
        ]
    }


def model_answer(**overrides):
    data = dict(VALID_IT)
    data.update(overrides)
    return answer_json(data)


def stored_item(fakes):
    """The single item written to DynamoDB."""
    assert fakes.table.put_item.call_count == 1
    return fakes.table.put_item.call_args.kwargs["Item"]


# Rule results of VALID_IT, as stored in the "checks" column.
VALID_CHECKS = json.dumps([
    {"rule": "vat_id_format", "outcome": "passed", "reasons": [],
     "inputs": {"fields": {"supplier_vat_id": "IT01234567890", "country": "IT"},
                "reference": []}},
    {"rule": "vat_rate_allowed", "outcome": "passed", "reasons": [],
     "inputs": {"fields": {"country": "IT", "vat_rate": 0.22},
                "reference": ["allowed_vat_rates"]}},
    {"rule": "math_consistency", "outcome": "passed", "reasons": [],
     "inputs": {"fields": {"net_total": 100.0, "vat_rate": 0.22, "vat_amount": 22.0,
                           "total_amount": 122.0},
                "reference": []}},
])

# Kept in DynamoDB only.
DYNAMODB_ONLY = ("ocr_text", "evidence", "expires_at")


def expected_record(fakes, invoice_id="INV-1001", **fields):
    """The result record as the handler builds it before storage."""
    record = {
        "invoice_id": invoice_id,
        "country": "IT",
        "vat_rate": 0.22,
        "vat_amount": 22.0,
        "net_total": 100.0,
        "total_amount": 122.0,
        "currency": "EUR",
        "supplier_vat_id": "IT01234567890",
        "status": "PASS",
        "reason": "Passed",
        "ocr_text": "\n".join(fakes.ocr_lines)[:3000],
        "timestamp": FIXED_TIMESTAMP,
        "record_version": 2,
        "pack": "vat_invoice_eu",
        "decision": "approved",
        "checks": VALID_CHECKS,
        "evidence": evidence_json(VALID_IT),
        "expires_at": EXPECTED_EXPIRES_AT,
    }
    record.update(fields)
    return record


def parquet_row(record):
    return {k: v for k, v in record.items() if k not in DYNAMODB_ONLY}


def without(item, *keys):
    return {k: v for k, v in item.items() if k not in keys}


def as_dynamo(record):
    return {
        k: (Decimal(str(v)) if isinstance(v, (float, int)) else v)
        for k, v in record.items()
        if v is not None
    }


OK_RESPONSE = {"statusCode": 200, "body": json.dumps("Validation complete")}


# --- happy path ---------------------------------------------------------------


def test_valid_invoice_passes_and_is_stored_everywhere(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    record = expected_record(fakes)
    assert stored_item(fakes) == as_dynamo(record)

    # Parquet: one row, same values as the record without the text from the
    # document and the expiry, uploaded under the prefix.
    assert len(fakes.parquet_tables) == 1
    assert fakes.parquet_tables[0].to_pylist() == [parquet_row(record)]
    upload = fakes.s3.upload_fileobj.call_args
    assert upload.args[1:] == (ENV["PARQUET_BUCKET"], "processed/parquet/INV-1001.parquet")
    assert fakes.tmp_files == {}  # temporary file removed

    # Slack is off by default.
    fakes.ssm.get_parameter.assert_not_called()
    fakes.http.request.assert_not_called()


def test_parquet_schema_v2_has_no_document_text(pipeline):
    """Changed on purpose: ocr_text is no longer in Parquet; decision, rule results,
    pack and record version are added. Evidence quotes stay in DynamoDB only."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(), None)

    schema = fakes.parquet_tables[0].schema
    assert [(f.name, str(f.type)) for f in schema] == [
        ("invoice_id", "string"),
        ("country", "string"),
        ("vat_rate", "double"),
        ("vat_amount", "double"),
        ("net_total", "double"),
        ("total_amount", "double"),
        ("currency", "string"),
        ("supplier_vat_id", "string"),
        ("status", "string"),
        ("reason", "string"),
        ("timestamp", "string"),
        ("record_version", "int64"),
        ("pack", "string"),
        ("decision", "string"),
        ("checks", "string"),
    ]


def test_textract_is_called_on_the_uploaded_object(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/sub/INV-7.pdf", bucket="b1"), None)

    fakes.textract.detect_document_text.assert_called_once_with(
        Document={"S3Object": {"Bucket": "b1", "Name": "raw/sub/INV-7.pdf"}}
    )
    assert stored_item(fakes)["invoice_id"] == "INV-7"


def test_bedrock_request_matches_golden(pipeline):
    """The model ID, prompt, system text, output schema and parameters sent to Bedrock.

    Changed on purpose with the LLM gateway: the call now uses the "haiku" alias
    (Claude Haiku 5.5, effort "low", no temperature) and structured outputs.
    Changed again when evidence was added: the schema wraps the pack's fields
    with a page and a quote per field, and the prompt asks for them.
    """
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(), None)

    model_id, body = fakes.bedrock_request()
    assert model_id == HAIKU_PROFILE_ID
    golden_path = GOLDEN_DIR / "bedrock_request_textract_claude.json"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        golden_path.parent.mkdir(exist_ok=True)
        golden_path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    assert body == json.loads(golden_path.read_text(encoding="utf-8"))


def test_ocr_text_is_cut_at_15000_chars_in_prompt_and_3000_in_record(pipeline):
    fakes = pipeline.fakes
    fakes.ocr_lines = ["A" * 9_999, "B" * 9_999]
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(), None)

    _, body = fakes.bedrock_request()
    # The message content is a list of blocks; the prompt is its only text block.
    [prompt_block] = body["messages"][0]["content"]
    prompt = prompt_block["text"]
    full_text = "\n".join(fakes.ocr_lines)
    assert full_text[:15000] in prompt
    assert full_text[:15001] not in prompt
    assert stored_item(fakes)["ocr_text"] == full_text[:3000]


def test_model_answer_inside_json_fence_fails(pipeline):
    """Changed on purpose: v3 cut the JSON out of a ```json fence. With structured
    outputs the answer must be plain JSON, so a fenced answer is a failed extraction."""
    fakes = pipeline.fakes
    fakes.model_text = "Here you are:\n```json\n" + model_answer() + "\n```\n"

    pipeline.handler(s3_event(), None)

    _assert_ai_failure_record(fakes)


def test_model_answer_inside_fence_without_language_tag_fails(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = "```\n" + model_answer() + "\n```"

    pipeline.handler(s3_event(), None)

    assert stored_item(fakes)["reason"] == "AI Extraction Failed"


def test_model_answer_with_numbers_as_strings_fails_the_extraction(pipeline):
    """Changed on purpose: v3 kept "0.22" as text and failed the rate check. The
    answer is now validated strictly against the pack schema, so a number
    written as text makes the extraction unusable."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(vat_rate="0.22")

    pipeline.handler(s3_event(), None)

    _assert_ai_failure_record(fakes)


def test_model_answer_that_is_a_json_list_fails_the_invoice(pipeline):
    """Changed on purpose: v3 crashed on a JSON list. The gateway rejects any answer
    that is not a JSON object, so the invoice is stored as a failed extraction."""
    fakes = pipeline.fakes
    fakes.model_text = "[1, 2]"

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    _assert_ai_failure_record(fakes)


def test_swiss_invoice_with_che_country_is_normalised_to_ch(pipeline):
    """Changed on purpose: dashes are now removed before the VAT ID format check,
    so "CHE-123.456.789 MWST" is valid (v3 rejected it). The stored ID is kept
    as extracted."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(
        supplier_vat_id="CHE-123.456.789 MWST",
        country="CHE",
        vat_rate=0.081,
        net_total=200.0,
        vat_amount=16.2,
        total_amount=216.2,
        currency="CHF",
    )

    pipeline.handler(s3_event(), None)

    assert without(stored_item(fakes), "checks", "evidence") == as_dynamo(
        without(expected_record(
            fakes,
            supplier_vat_id="CHE-123.456.789 MWST",
            country="CH",
            vat_rate=0.081,
            net_total=200.0,
            vat_amount=16.2,
            total_amount=216.2,
            currency="CHF",
        ), "checks", "evidence")
    )


def test_swiss_vat_id_without_dash_passes(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer(
        supplier_vat_id="CHE123.456.789 MWST",
        country="CH",
        vat_rate=0.081,
        net_total=200.0,
        vat_amount=16.2,
        total_amount=216.2,
        currency="CHF",
    )

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "PASS"
    assert item["reason"] == "Passed"
    assert item["supplier_vat_id"] == "CHE123.456.789 MWST"


# --- validation failures --------------------------------------------------------


MISSING_VAT_ID_REVIEW = (
    "Missing VAT ID; math_consistency skipped: an earlier check failed; "
    "Missing value: supplier_vat_id"
)


@pytest.mark.parametrize(
    "overrides, decision, reason",
    [
        ({"supplier_vat_id": "IT123"}, "rejected", "Invalid VAT ID format for IT"),
        ({"supplier_vat_id": None}, "review", MISSING_VAT_ID_REVIEW),
        ({"supplier_vat_id": ""}, "review", MISSING_VAT_ID_REVIEW),
        (
            {"supplier_vat_id": "US123456", "country": "US"},
            "review",
            "vat_rate_allowed skipped: Country code 'US' not supported",
        ),
        (
            {"vat_rate": 0.19, "vat_amount": 19.0, "total_amount": 119.0},
            "rejected",
            "Invalid VAT rate 0.19 for country IT",
        ),
        (
            {"supplier_vat_id": "IT123", "vat_rate": 0.19},
            "rejected",
            "Invalid VAT ID format for IT; Invalid VAT rate 0.19 for country IT",
        ),
        (
            {"supplier_vat_id": "DE123456789"},
            "rejected",
            "Invalid VAT ID format for IT",
        ),
        (
            {"country": "it"},
            "review",
            "vat_rate_allowed skipped: Country code 'it' not supported",
        ),
        (
            {"country": None},
            "review",
            "Invalid VAT ID format for None; vat_rate_allowed skipped: country is missing; "
            "math_consistency skipped: an earlier check failed; Missing value: country",
        ),
    ],
)
def test_rule_failures_give_fail_with_decision_and_reason(pipeline, overrides, decision, reason):
    """Changed on purpose: every failure is still FAIL, but the record now says
    whether the document is rejected (a failed check on values with evidence)
    or needs review (a missing value, an unsupported country), with all the
    reasons. An unsupported country was a failed check; it is now skipped."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(**overrides)

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "FAIL"
    assert item["decision"] == decision
    assert item["reason"] == reason


def test_missing_values_are_stored_as_na_or_left_out(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer(supplier_vat_id=None, currency=None)

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["supplier_vat_id"] == "N/A"
    assert item["currency"] == "N/A"


def test_all_three_math_checks_fail_with_their_reasons(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer(vat_amount=20.0, total_amount=125.0)

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "FAIL"
    assert item["decision"] == "rejected"
    assert item["reason"] == (
        "Math Fail: Net * Rate (22.0) != VAT (20.0); "
        "Math Fail: Net + VAT (120.0) != Total (125.0); "
        "Math Fail: Total - VAT (105.0) != Net (100.0)"
    )


def test_math_tolerance_of_five_cents_passes(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer(vat_amount=22.04, total_amount=122.04)

    pipeline.handler(s3_event(), None)

    assert stored_item(fakes)["status"] == "PASS"


def test_math_is_not_checked_after_a_rule_failure(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer(supplier_vat_id="IT123", total_amount=999.0)

    pipeline.handler(s3_event(), None)

    assert stored_item(fakes)["reason"] == "Invalid VAT ID format for IT"


def test_math_is_skipped_when_a_number_is_missing_and_goes_to_review(pipeline):
    """Changed on purpose: v3 passed an invoice without a total (math skipped).
    A missing required value now sends the document to review."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(total_amount=None)

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "FAIL"
    assert item["decision"] == "review"
    assert item["reason"] == (
        "math_consistency skipped: net, VAT rate, VAT or total is missing; "
        "Missing value: total_amount"
    )
    assert "total_amount" not in item  # None values are not written to DynamoDB
    assert fakes.parquet_tables[0].to_pylist()[0]["total_amount"] is None


def test_pdf_extension_is_removed_from_invoice_id_in_any_letter_case(pipeline):
    """Changed on purpose: v3 removed only a lower-case ".pdf" (anywhere in the
    name); now only the trailing extension is removed, in any letter case."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/INV-1.PDF"), None)

    assert stored_item(fakes)["invoice_id"] == "INV-1"
    upload = fakes.s3.upload_fileobj.call_args
    assert upload.args[2] == "processed/parquet/INV-1.parquet"


def test_object_key_is_used_as_received_without_url_decoding(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/My+Invoice%201.pdf"), None)

    fakes.textract.detect_document_text.assert_called_once_with(
        Document={"S3Object": {"Bucket": "test-invoice-bucket", "Name": "raw/My+Invoice%201.pdf"}}
    )
    assert stored_item(fakes)["invoice_id"] == "My+Invoice%201"


def test_only_the_first_record_of_the_event_is_processed(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    event = s3_event(key="raw/FIRST.pdf")
    event["Records"].append(s3_event(key="raw/SECOND.pdf")["Records"][0])

    pipeline.handler(event, None)

    assert fakes.textract.detect_document_text.call_count == 1
    assert stored_item(fakes)["invoice_id"] == "FIRST"


# --- model failures -------------------------------------------------------------


def _assert_ai_failure_record(fakes):
    assert stored_item(fakes) == as_dynamo(
        expected_record(
            fakes,
            country="N/A",
            vat_rate=0.0,
            vat_amount=0.0,
            net_total=0.0,
            total_amount=0.0,
            currency="N/A",
            supplier_vat_id="N/A",
            status="FAIL",
            reason="AI Extraction Failed",
            decision="review",
            checks="[]",
            evidence="{}",
        )
    )


def test_model_answer_that_is_not_json_fails_the_invoice(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = "Sorry, I cannot read this invoice."

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    _assert_ai_failure_record(fakes)


def test_bedrock_error_fails_the_invoice(pipeline):
    fakes = pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = RuntimeError("throttled")

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    _assert_ai_failure_record(fakes)


def test_empty_model_object_counts_as_failure(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = "{}"

    pipeline.handler(s3_event(), None)

    _assert_ai_failure_record(fakes)


# --- input checks ---------------------------------------------------------------


def test_file_over_2_mb_is_skipped_without_any_aws_call(pipeline):
    fakes = pipeline.fakes

    response = pipeline.handler(s3_event(size=TWO_MB + 1), None)

    assert response == {"statusCode": 400, "body": "File too large"}
    fakes.s3.get_object.assert_not_called()
    fakes.textract.detect_document_text.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_file_of_exactly_2_mb_is_processed(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    response = pipeline.handler(s3_event(size=TWO_MB), None)

    assert response == OK_RESPONSE


def test_file_that_is_not_a_pdf_is_skipped(pipeline):
    fakes = pipeline.fakes
    fakes.pdf_header = b"\x89PNG"

    response = pipeline.handler(s3_event(), None)

    assert response == {"statusCode": 400, "body": "Invalid file type"}
    fakes.s3.get_object.assert_called_once_with(
        Bucket="test-invoice-bucket", Key="raw/INV-1001.pdf", Range="bytes=0-4"
    )
    fakes.textract.detect_document_text.assert_not_called()
    fakes.table.put_item.assert_not_called()


# --- AWS errors -----------------------------------------------------------------


def test_textract_error_is_raised_and_nothing_is_stored(pipeline):
    fakes = pipeline.fakes
    fakes.textract.detect_document_text.side_effect = RuntimeError("textract down")

    with pytest.raises(RuntimeError, match="textract down"):
        pipeline.handler(s3_event(), None)

    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_dynamodb_error_is_raised(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    fakes.table.put_item.side_effect = RuntimeError("dynamodb down")

    with pytest.raises(RuntimeError, match="dynamodb down"):
        pipeline.handler(s3_event(), None)

    fakes.s3.upload_fileobj.assert_not_called()


def test_parquet_upload_error_is_logged_and_processing_continues(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    fakes.s3.upload_fileobj.side_effect = RuntimeError("s3 down")

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    assert fakes.tmp_files == {"/tmp/INV-1001.parquet": b"PAR1-fake"}  # not removed on error
    fakes.http.request.assert_called_once()


def test_missing_rates_table_fails_before_any_aws_call(pipeline):
    """Changed on purpose: the rates table ships with the pack instead of being
    read from S3. A missing table now stops the pack from loading, before any
    AWS call (v3 failed after OCR and the model call)."""
    fakes = pipeline.fakes
    rates = pipeline.pack.path / "reference" / "allowed-vat-rates.csv"
    rates.unlink()

    with pytest.raises(ValueError, match="allowed-vat-rates.csv"):
        pipeline.handler(s3_event(), None)

    fakes.s3.get_object.assert_not_called()
    fakes.textract.detect_document_text.assert_not_called()
    fakes.table.put_item.assert_not_called()


# --- Slack and caches -------------------------------------------------------------


def test_slack_message_is_sent_when_configured(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer(vat_rate=0.19, vat_amount=19.0, total_amount=119.0)

    pipeline.handler(s3_event(), None)

    fakes.ssm.get_parameter.assert_called_once_with(
        Name="/docai/dev/slack-webhook", WithDecryption=True
    )
    fakes.http.request.assert_called_once_with(
        "POST",
        fakes.slack_url,
        body=json.dumps(
            {"text": "Invoice INV-1001 | IT | rejected | Invalid VAT rate 0.19 for country IT"}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )


def test_slack_message_after_ai_failure_uses_raw_country(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = "not json"

    pipeline.handler(s3_event(), None)

    sent = json.loads(fakes.http.request.call_args.kwargs["body"])
    assert sent == {"text": "Invoice INV-1001 | None | review | AI Extraction Failed"}


def test_slack_errors_do_not_stop_processing(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    fakes.ssm.get_parameter.side_effect = RuntimeError("ssm down")

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    fakes.http.request.assert_not_called()


def test_rates_table_is_not_read_from_s3_and_slack_url_is_read_once(make_pipeline, monkeypatch):
    """Changed on purpose: the rates table comes from the pack, so no S3 read at all
    (v3 read it once per container). The Slack URL is still read once."""
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/A.pdf"), None)
    pipeline.handler(s3_event(key="raw/B.pdf"), None)

    full_reads = [
        c for c in fakes.s3.get_object.call_args_list if "Range" not in c.kwargs
    ]
    assert full_reads == []
    assert fakes.ssm.get_parameter.call_count == 1
    assert fakes.http.request.call_count == 2
