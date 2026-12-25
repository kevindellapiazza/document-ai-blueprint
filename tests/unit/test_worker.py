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
only an approved document is PASS. Record version 3 (changed on purpose): the
same columns for every pack, with the extracted fields as JSON plus the pack's
summary columns, a document ID that holds the batch, and the cost per document.
Queue and claim (changed on purpose): the handler takes SQS messages carrying the
S3 notification and returns the failed message IDs instead of raising; each
document is claimed in the status table before any paid call, so the table gets
two writes (the claim, then the final record with state "done" and the file
hash); batch_id is the Parquet folder (batch_id=<batch>/) instead of a column.
The pack's own extractor ("claude_pdf") is covered in test_worker_claude_pdf.py.
"""

import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from conftest import (
    ENV,
    EXPECTED_EXPIRES_AT,
    FIXED_TIMESTAMP,
    answer_json,
    evidence_json,
    sqs_event,
)

GOLDEN_DIR = Path(__file__).resolve().parents[1] / "golden"
FOUR_MB = 4 * 1024 * 1024
# The "haiku" alias of the test models (tests/fixtures/models.yaml), through the
# EU inference profile.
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


def s3_record(key="raw/INV-1001.pdf", size=50_000, bucket="test-invoice-bucket"):
    return {"bucket": {"name": bucket}, "object": {"key": key, "size": size}}


def s3_event(key="raw/INV-1001.pdf", size=50_000, bucket="test-invoice-bucket"):
    """An SQS event whose message carries the S3 notification of one upload."""
    return sqs_event(s3_record(key, size, bucket))


def model_answer(**overrides):
    data = dict(VALID_IT)
    data.update(overrides)
    return answer_json(data)


def stored_item(fakes):
    """The final record written to DynamoDB, after the claim."""
    assert fakes.table.put_item.call_count == 2
    return fakes.table.put_item.call_args.kwargs["Item"]


def final_items(fakes):
    """Final records (state "done") written to DynamoDB, claims left out."""
    items = [c.kwargs["Item"] for c in fakes.table.put_item.call_args_list]
    return [i for i in items if i["state"] == "done"]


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
DYNAMODB_ONLY = ("ocr_text", "evidence", "expires_at", "content_hash", "state")

# Cost of one document, computed by hand from src/config/pricing.yaml. The fake
# Bedrock answer uses 1,000 input and 100 output tokens on Claude Haiku 5.5
# (0.11 and 0.55 USD per million): 0.000110 + 0.000055 = 0.000165 USD. Textract:
# 0.0015 USD per page. Lambda: no context in these tests, so 0. EUR = USD / 1.0678.
MODEL_USD = 0.000165
TEXTRACT_USD = 0.0015


def usage_json(model=True, textract_pages=1):
    """The usage column: model answered (tokens counted) or not, Textract pages."""
    model_usd = MODEL_USD if model else 0.0
    textract_usd = TEXTRACT_USD * textract_pages
    return json.dumps({
        "model_id": "anthropic.claude-haiku-5-5" if model else None,
        "input_tokens": 1000 if model else 0,
        "output_tokens": 100 if model else 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "textract_pages": textract_pages,
        "lambda_ms": 2000,
        "lambda_memory_mb": 0,
        "cost_usd": {
            "model": round(model_usd, 8),
            "textract": round(textract_usd, 8),
            "lambda": 0.0,
            "total": round(model_usd + textract_usd, 8),
        },
        "usd_per_eur": 1.0678,
        "exchange_rate_date": "2026-12-23",
        "price_dates": {"model": "2026-12-22", "textract": "2026-11-18", "lambda": "2026-12-10"},
    })


# 0.001665 USD / 1.0678 = 0.00155928 EUR; without a model answer 0.0015 USD = 0.00140476 EUR.
COST_EUR = 0.00155928
COST_EUR_NO_MODEL = 0.00140476


def expected_record(fakes, document_id="single/INV-1001", fields=VALID_IT, **columns):
    """The result record as the handler builds it before storage."""
    record = {
        "document_id": document_id,
        "batch_id": document_id.split("/")[0],
        "source_key": "raw/INV-1001.pdf",
        "pack": "vat_invoice_eu",
        "record_version": 4,
        "decision": "approved",
        "status": "PASS",
        "reason": "Passed",
        "reason_code": "",
        "country": (fields or {}).get("country"),
        "total_amount": (fields or {}).get("total_amount"),
        "currency": (fields or {}).get("currency"),
        "fields": json.dumps(fields) if fields is not None else None,
        "checks": VALID_CHECKS,
        "cost_eur": COST_EUR,
        "usage": usage_json(),
        "timestamp": FIXED_TIMESTAMP,
        "ocr_text": "\n".join(fakes.ocr_lines)[:3000],
        "evidence": evidence_json(fields or {}),
        "expires_at": EXPECTED_EXPIRES_AT,
        "content_hash": hashlib.sha256(fakes.pdf_bytes).hexdigest(),
        "state": "done",
    }
    record.update(columns)
    return record


def parquet_row(record):
    """Parquet: no DynamoDB-only columns, and batch_id is the folder name."""
    return {k: v for k, v in record.items() if k not in (*DYNAMODB_ONLY, "batch_id")}


def without(item, *keys):
    return {k: v for k, v in item.items() if k not in keys}


def as_dynamo(record):
    return {
        k: (Decimal(str(v)) if isinstance(v, (float, int)) else v)
        for k, v in record.items()
        if v is not None
    }


# No failed message: SQS deletes the message.
OK_RESPONSE = {"batchItemFailures": []}
FAILED_RESPONSE = {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


# --- happy path ---------------------------------------------------------------


def test_valid_invoice_passes_and_is_stored_everywhere(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    record = expected_record(fakes)
    assert stored_item(fakes) == as_dynamo(record)

    # Parquet: one row, same values as the record without the text from the
    # document and the expiry, uploaded under the prefix and the batch.
    assert len(fakes.parquet_tables) == 1
    assert fakes.parquet_tables[0].to_pylist() == [parquet_row(record)]
    upload = fakes.s3.upload_fileobj.call_args
    assert upload.args[1:] == (
        ENV["PARQUET_BUCKET"], "processed/parquet/batch_id=single/INV-1001.parquet"
    )
    assert upload.args[0].getvalue() == b"PAR1-fake"  # built in memory, not in /tmp

    # Slack is off by default.
    fakes.ssm.get_parameter.assert_not_called()
    fakes.http.request.assert_not_called()


def test_parquet_schema_is_generic_and_has_no_document_text(pipeline):
    """Changed on purpose (record v3): the invoice fields are one JSON column
    (fields) plus the pack's summary columns; source key, cost and usage are
    added. Record v4 adds reason_code after reason (an additive change).
    No text from the document (ocr_text, evidence quotes) in Parquet.
    batch_id is the folder name (Glue/Athena partition), not a column in the file."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(), None)

    schema = fakes.parquet_tables[0].schema
    assert [(f.name, str(f.type)) for f in schema] == [
        ("document_id", "string"),
        ("source_key", "string"),
        ("pack", "string"),
        ("record_version", "int64"),
        ("decision", "string"),
        ("status", "string"),
        ("reason", "string"),
        ("reason_code", "string"),
        ("country", "string"),
        ("total_amount", "double"),
        ("currency", "string"),
        ("fields", "string"),
        ("checks", "string"),
        ("cost_eur", "double"),
        ("usage", "string"),
        ("timestamp", "string"),
    ]


def test_parquet_schema_is_the_same_after_a_failed_extraction(pipeline):
    """Missing values are typed nulls, so every file has the same schema."""
    fakes = pipeline.fakes
    fakes.model_text = "not json"

    pipeline.handler(s3_event(), None)

    schema = fakes.parquet_tables[0].schema
    assert str(schema.field("total_amount").type) == "double"
    row = fakes.parquet_tables[0].to_pylist()[0]
    assert row["fields"] is None and row["total_amount"] is None


def test_textract_is_called_on_the_uploaded_object(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/sub/INV-7.pdf", bucket="b1"), None)

    fakes.textract.detect_document_text.assert_called_once_with(
        Document={"S3Object": {"Bucket": "b1", "Name": "raw/sub/INV-7.pdf"}}
    )
    assert stored_item(fakes)["document_id"] == "sub/INV-7"
    assert stored_item(fakes)["batch_id"] == "sub"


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
        without(expected_record(fakes, fields={
            **VALID_IT,
            "supplier_vat_id": "CHE-123.456.789 MWST",
            "country": "CH",
            "vat_rate": 0.081,
            "net_total": 200.0,
            "vat_amount": 16.2,
            "total_amount": 216.2,
            "currency": "CHF",
        }), "checks", "evidence")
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
    assert json.loads(item["fields"])["supplier_vat_id"] == "CHE123.456.789 MWST"


# --- validation failures --------------------------------------------------------


MISSING_VAT_ID_REVIEW = (
    "Missing VAT ID; math_consistency skipped: an earlier check failed; "
    "Missing value: supplier_vat_id"
)


@pytest.mark.parametrize(
    "overrides, decision, reason, reason_code",
    [
        ({"supplier_vat_id": "IT123"}, "rejected", "Invalid VAT ID format for IT",
         "check_failed"),
        ({"supplier_vat_id": None}, "review", MISSING_VAT_ID_REVIEW, "check_failed"),
        ({"supplier_vat_id": ""}, "review", MISSING_VAT_ID_REVIEW, "check_failed"),
        (
            {"supplier_vat_id": "US123456", "country": "US"},
            "review",
            "vat_rate_allowed out of scope: Country code 'US' not supported",
            "out_of_scope",
        ),
        (
            {"vat_rate": 0.19, "vat_amount": 19.0, "total_amount": 119.0},
            "rejected",
            "Invalid VAT rate 0.19 for country IT",
            "check_failed",
        ),
        (
            {"supplier_vat_id": "IT123", "vat_rate": 0.19},
            "rejected",
            "Invalid VAT ID format for IT; Invalid VAT rate 0.19 for country IT",
            "check_failed",
        ),
        (
            {"supplier_vat_id": "DE123456789"},
            "rejected",
            "Invalid VAT ID format for IT",
            "check_failed",
        ),
        (
            {"country": "it"},
            "review",
            "vat_rate_allowed out of scope: Country code 'it' not supported",
            "out_of_scope",
        ),
        (
            {"country": None},
            "review",
            "Invalid VAT ID format for None; vat_rate_allowed skipped: country is missing; "
            "math_consistency skipped: an earlier check failed; Missing value: country",
            "check_failed",
        ),
    ],
)
def test_rule_failures_give_fail_with_decision_and_reason(
    pipeline, overrides, decision, reason, reason_code
):
    """Changed on purpose: every failure is still FAIL, but the record now says
    whether the document is rejected (a failed check on values with evidence)
    or needs review (a missing value, an unsupported country), with all the
    reasons and one reason code. An unsupported country was a failed check; it
    is now out of scope."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(**overrides)

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "FAIL"
    assert item["decision"] == decision
    assert item["reason"] == reason
    assert item["reason_code"] == reason_code


def test_unsupported_country_with_wrong_total_goes_to_review_not_rejected(pipeline):
    """The pack does not cover Austria, so it cannot reject the invoice even
    though the math check fails. The reason code is stored in DynamoDB and Parquet."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(
        supplier_vat_id="ATU12345678", country="AT", vat_rate=0.2,
        vat_amount=20.0, total_amount=125.0,
    )

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert (item["decision"], item["reason_code"]) == ("review", "out_of_scope")
    assert item["reason"].startswith(
        "vat_rate_allowed out of scope: Country code 'AT' not supported; Math Fail:"
    )
    row = fakes.parquet_tables[0].to_pylist()[0]
    assert (row["decision"], row["reason_code"]) == ("review", "out_of_scope")


def test_missing_values_are_null_in_fields_and_left_out_of_summary_columns(pipeline):
    """Changed on purpose (record v3): no "N/A" placeholder any more. A missing
    value is null in the fields JSON; a missing summary column is not written."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer(supplier_vat_id=None, currency=None)

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    fields = json.loads(item["fields"])
    assert fields["supplier_vat_id"] is None and fields["currency"] is None
    assert "currency" not in item
    assert "supplier_vat_id" not in item  # not a summary column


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


def test_pdf_extension_is_removed_from_document_id_in_any_letter_case(pipeline):
    """Changed on purpose: v3 removed only a lower-case ".pdf" (anywhere in the
    name); now only the trailing extension is removed, in any letter case."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/INV-1.PDF"), None)

    assert stored_item(fakes)["document_id"] == "single/INV-1"
    upload = fakes.s3.upload_fileobj.call_args
    assert upload.args[2] == "processed/parquet/batch_id=single/INV-1.parquet"


def test_object_key_is_url_decoded(pipeline):
    """Changed on purpose: S3 events carry the key URL-encoded ("+" for a space);
    v3 used it as received, so Textract was asked for an object that does not exist."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/b-1/My+Invoice%201.pdf"), None)

    fakes.textract.detect_document_text.assert_called_once_with(
        Document={"S3Object": {"Bucket": "test-invoice-bucket", "Name": "raw/b-1/My Invoice 1.pdf"}}
    )
    item = stored_item(fakes)
    assert item["document_id"] == "b-1/My Invoice 1"
    assert item["source_key"] == "raw/b-1/My Invoice 1.pdf"


@pytest.mark.parametrize(
    "key, batch_id, document_id",
    [
        ("raw/INV-1001.pdf", "single", "single/INV-1001"),
        ("raw/2026-12-24_a1/INV-1001.pdf", "2026-12-24_a1", "2026-12-24_a1/INV-1001"),
    ],
)
def test_batch_id_comes_from_the_upload_folder(pipeline, key, batch_id, document_id):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key=key), None)

    item = stored_item(fakes)
    assert (item["batch_id"], item["document_id"], item["source_key"]) == (
        batch_id, document_id, key
    )


def test_same_file_in_two_batches_gives_two_records(pipeline):
    """The batch is part of the document ID: re-uploading the same invoices in a
    new batch processes them again instead of overwriting the old record."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/batch-1/INV-1001.pdf"), None)
    pipeline.handler(s3_event(key="raw/batch-2/INV-1001.pdf"), None)

    ids = [item["document_id"] for item in final_items(fakes)]
    assert ids == ["batch-1/INV-1001", "batch-2/INV-1001"]
    assert fakes.bedrock.invoke_model.call_count == 2


@pytest.mark.parametrize(
    "key",
    [
        "raw/a/b/INV-1.pdf",         # folder too deep
        "raw/bad batch!/INV-1.pdf",  # batch ID with characters outside A-Z a-z 0-9 - _
        "raw/-batch/INV-1.pdf",      # batch ID must start with a letter or digit
        "raw/" + "b" * 65 + "/INV-1.pdf",  # batch ID longer than 64
        "raw/batch/.pdf",            # no file name
        "other/INV-1.pdf",           # outside raw/
    ],
)
def test_invalid_object_key_is_skipped_with_a_warning(pipeline, key, caplog):
    fakes = pipeline.fakes

    response = pipeline.handler(s3_event(key=key), None)

    assert response == OK_RESPONSE  # skipped: the message is not retried
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and key in warnings[0].getMessage()
    fakes.s3.get_object.assert_not_called()
    fakes.textract.detect_document_text.assert_not_called()
    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_every_record_of_a_message_is_processed(pipeline):
    """Changed on purpose: v3 processed only the first record of an S3 event."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    event = sqs_event(s3_record(key="raw/FIRST.pdf"), s3_record(key="raw/SECOND.pdf"))

    pipeline.handler(event, None)

    assert fakes.textract.detect_document_text.call_count == 2
    assert [i["document_id"] for i in final_items(fakes)] == ["single/FIRST", "single/SECOND"]


# --- model failures -------------------------------------------------------------


def _assert_ai_failure_record(fakes, model_answered=True):
    """Changed on purpose (record v3): no fields and no summary columns instead of
    "N/A" and 0.0. The tokens of an unusable answer are still counted in the cost."""
    assert stored_item(fakes) == as_dynamo(
        expected_record(
            fakes,
            fields=None,
            status="FAIL",
            reason="AI Extraction Failed",
            reason_code="extraction_failed",
            decision="review",
            checks="[]",
            evidence="{}",
            cost_eur=COST_EUR if model_answered else COST_EUR_NO_MODEL,
            usage=usage_json(model=model_answered),
        )
    )


def test_model_answer_that_is_not_json_fails_the_invoice(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = "Sorry, I cannot read this invoice."

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    _assert_ai_failure_record(fakes)


def test_bedrock_error_fails_the_invoice(pipeline):
    """A model error that is not transient (see test_worker_queue for throttling)."""
    fakes = pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = RuntimeError("model broke")

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    _assert_ai_failure_record(fakes, model_answered=False)  # only Textract is paid


def test_empty_model_object_counts_as_failure(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = "{}"

    pipeline.handler(s3_event(), None)

    _assert_ai_failure_record(fakes)


# --- input checks ---------------------------------------------------------------


def test_file_over_4_mb_is_skipped_without_any_aws_call(pipeline):
    """Changed on purpose: the limit is 4 MB (MAX_FILE_SIZE_MB), was 2 MB."""
    fakes = pipeline.fakes

    response = pipeline.handler(s3_event(size=FOUR_MB + 1), None)

    assert response == OK_RESPONSE
    fakes.s3.get_object.assert_not_called()
    fakes.textract.detect_document_text.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_file_of_exactly_4_mb_is_processed(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    response = pipeline.handler(s3_event(size=FOUR_MB), None)

    assert response == OK_RESPONSE


def test_file_that_is_not_a_pdf_is_skipped(pipeline):
    """Changed on purpose: the file is read once (full read, it is reused for the
    page count and the hash) instead of a 5-byte range read."""
    fakes = pipeline.fakes
    fakes.pdf_bytes = b"\x89PNG\r\n"

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    fakes.s3.get_object.assert_called_once_with(
        Bucket="test-invoice-bucket", Key="raw/INV-1001.pdf"
    )
    fakes.textract.detect_document_text.assert_not_called()
    fakes.table.put_item.assert_not_called()


# --- AWS errors -----------------------------------------------------------------


def test_textract_error_fails_the_message_and_no_result_is_stored(pipeline, caplog):
    """Changed on purpose: the error is reported as a failed message (SQS retries
    it) instead of raised; only the claim was written, which a retry can take
    over once it is stale."""
    fakes = pipeline.fakes
    fakes.textract.detect_document_text.side_effect = RuntimeError("textract down")

    response = pipeline.handler(s3_event(), None)

    assert response == FAILED_RESPONSE
    assert "textract down" in caplog.text
    fakes.bedrock.invoke_model.assert_not_called()
    assert fakes.table.put_item.call_count == 1  # the claim only
    assert final_items(fakes) == []


def test_dynamodb_error_fails_the_message(pipeline):
    """Changed on purpose: reported as a failed message instead of raised."""
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    fakes.table.put_item.side_effect = [None, RuntimeError("dynamodb down")]

    response = pipeline.handler(s3_event(), None)

    assert response == FAILED_RESPONSE
    fakes.s3.upload_fileobj.assert_not_called()


def test_parquet_upload_error_is_logged_and_processing_continues(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    fakes.s3.upload_fileobj.side_effect = RuntimeError("s3 down")

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    assert len(final_items(fakes)) == 1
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
            {"text": "Rejected: single/INV-1001 (batch single) · failed checks: "
                     "Invalid VAT rate 0.19 for country IT"}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )


def test_slack_message_after_ai_failure(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = "not json"

    pipeline.handler(s3_event(), None)

    sent = json.loads(fakes.http.request.call_args.kwargs["body"])
    assert sent == {"text": "To check: single/INV-1001 (batch single) · AI Extraction Failed"}


def test_slack_message_for_an_approved_document_shows_the_cost(make_pipeline, monkeypatch):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/b-7/INV-1001.pdf"), None)

    sent = json.loads(fakes.http.request.call_args.kwargs["body"])
    assert sent == {"text": "Approved: b-7/INV-1001 (batch b-7) · cost 0.00156 EUR"}


@pytest.mark.parametrize("answer", ["approved", "review", "rejected"])
def test_slack_message_never_contains_quotes_or_document_text(make_pipeline, monkeypatch, answer):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.ocr_lines = ["SECRET-OCR-LINE Invoice", "Total 122.00 EUR"]
    overrides = {"approved": {}, "review": {"currency": None},
                 "rejected": {"vat_rate": 0.19, "vat_amount": 19.0, "total_amount": 119.0}}
    fakes.model_text = model_answer(**overrides[answer])

    pipeline.handler(s3_event(), None)

    assert stored_item(fakes)["decision"] == answer
    text = json.loads(fakes.http.request.call_args.kwargs["body"])["text"]
    assert "on the invoice" not in text  # the evidence quotes made by answer_json
    assert "SECRET-OCR-LINE" not in text


def test_slack_http_error_is_logged(make_pipeline, monkeypatch, caplog):
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()
    fakes.http.request.return_value.status = 404

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    assert "Slack notification rejected: HTTP 404" in caplog.text


@pytest.mark.parametrize("setting", ["STATUS_TABLE_NAME", "PACK", "DOCUMENT_RETENTION_DAYS"])
def test_missing_setting_fails_before_any_aws_call(pipeline, monkeypatch, setting):
    fakes = pipeline.fakes
    monkeypatch.delenv(setting)

    with pytest.raises(KeyError, match=setting):
        pipeline.handler(s3_event(), None)

    fakes.s3.get_object.assert_not_called()
    fakes.textract.detect_document_text.assert_not_called()
    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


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
    """Changed on purpose: the rates table comes from the pack, so it is never read
    from S3 (v3 read it once per container). The Slack URL is still read once."""
    monkeypatch.setenv("SLACK_PARAMETER_NAME", "/docai/dev/slack-webhook")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = model_answer()

    pipeline.handler(s3_event(key="raw/A.pdf"), None)
    pipeline.handler(s3_event(key="raw/B.pdf"), None)

    # Only the uploaded documents are read (once each), never a rates table.
    read_keys = [c.kwargs["Key"] for c in fakes.s3.get_object.call_args_list]
    assert read_keys == ["raw/A.pdf", "raw/B.pdf"]
    assert fakes.ssm.get_parameter.call_count == 1
    assert fakes.http.request.call_count == 2
