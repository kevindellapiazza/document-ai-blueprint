"""The extraction Lambda with the default extractor, "claude_pdf".

Claude reads the PDF directly, so Textract is never called and the stored record
has an empty ocr_text. Everything after extraction (checks, DynamoDB, Parquet,
Slack) is the same as on the Textract path. Every AWS service is faked.
"""

import base64
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from conftest import ENV, FIXED_TIMESTAMP

GOLDEN_DIR = Path(__file__).resolve().parents[1] / "golden"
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
OK_RESPONSE = {"statusCode": 200, "body": json.dumps("Validation complete")}


def s3_event(key="raw/INV-1001.pdf", size=50_000, bucket="test-invoice-bucket"):
    return {
        "Records": [
            {"s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": size}}}
        ]
    }


def record(**fields):
    base = {
        "invoice_id": "INV-1001",
        **VALID_IT,
        "status": "PASS",
        "reason": "Passed",
        "ocr_text": "",
        "timestamp": FIXED_TIMESTAMP,
    }
    base.update(fields)
    return base


def as_dynamo(rec):
    return {
        k: (Decimal(str(v)) if isinstance(v, (float, int)) else v)
        for k, v in rec.items()
        if v is not None
    }


def stored_item(fakes):
    assert fakes.table.put_item.call_count == 1
    return fakes.table.put_item.call_args.kwargs["Item"]


def document_reads(fakes):
    """Full-object reads of the uploaded document (not the PDF signature check)."""
    return [
        c.kwargs for c in fakes.s3.get_object.call_args_list
        if "Range" not in c.kwargs and c.kwargs["Key"] != ENV["CONFIG_FILE_KEY"]
    ]


@pytest.fixture
def pipeline(make_pipeline, monkeypatch):
    monkeypatch.delenv("EXTRACTOR")  # unset: the default extractor applies
    return make_pipeline()


def test_valid_invoice_passes_with_empty_ocr_text(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = json.dumps(VALID_IT)

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    assert stored_item(fakes) == as_dynamo(record())
    assert fakes.parquet_tables[0].to_pylist() == [record()]
    fakes.textract.detect_document_text.assert_not_called()
    assert document_reads(fakes) == [{"Bucket": "test-invoice-bucket", "Key": "raw/INV-1001.pdf"}]


def test_bedrock_request_matches_golden(pipeline):
    """The PDF goes first as a base64 document block, then the instructions."""
    fakes = pipeline.fakes
    fakes.model_text = json.dumps(VALID_IT)

    pipeline.handler(s3_event(), None)

    model_id, body = fakes.bedrock_request()
    assert model_id == HAIKU_PROFILE_ID
    document, text = body["messages"][0]["content"]
    assert document["source"]["data"] == base64.b64encode(fakes.pdf_bytes).decode()
    assert text["type"] == "text"
    golden_path = GOLDEN_DIR / "bedrock_request_claude_pdf.json"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        golden_path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    assert body == json.loads(golden_path.read_text(encoding="utf-8"))


def test_rule_failure_is_stored_as_on_the_textract_path(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = json.dumps({**VALID_IT, "vat_rate": 0.19})

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "FAIL"
    assert item["reason"] == "Invalid VAT rate 0.19 for country IT"


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", "{}"])
def test_unusable_model_answer_fails_the_invoice(pipeline, answer):
    fakes = pipeline.fakes
    fakes.model_text = answer

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    assert stored_item(fakes) == as_dynamo(
        record(
            country="N/A", vat_rate=0.0, vat_amount=0.0, net_total=0.0,
            total_amount=0.0, currency="N/A", supplier_vat_id="N/A",
            status="FAIL", reason="AI Extraction Failed",
        )
    )


def test_bedrock_error_fails_the_invoice(pipeline):
    fakes = pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = RuntimeError("throttled")

    pipeline.handler(s3_event(), None)

    assert stored_item(fakes)["reason"] == "AI Extraction Failed"


def test_document_read_error_is_raised_and_nothing_is_stored(pipeline):
    fakes = pipeline.fakes
    original = fakes.s3.get_object.side_effect

    def get_object(Bucket, Key, Range=None):
        if Range is None and Key == "raw/INV-1001.pdf":
            raise RuntimeError("s3 read failed")
        return original(Bucket=Bucket, Key=Key, Range=Range)

    fakes.s3.get_object.side_effect = get_object

    with pytest.raises(RuntimeError, match="s3 read failed"):
        pipeline.handler(s3_event(), None)

    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_empty_extractor_setting_means_the_default(make_pipeline, monkeypatch):
    monkeypatch.setenv("EXTRACTOR", "")
    pipeline = make_pipeline()
    fakes = pipeline.fakes
    fakes.model_text = json.dumps(VALID_IT)

    pipeline.handler(s3_event(), None)

    fakes.textract.detect_document_text.assert_not_called()
    assert stored_item(fakes)["status"] == "PASS"


def test_unknown_extractor_fails_before_any_aws_call(make_pipeline, monkeypatch):
    monkeypatch.setenv("EXTRACTOR", "bda")
    pipeline = make_pipeline()
    fakes = pipeline.fakes

    with pytest.raises(ValueError, match="unknown extractor 'bda'"):
        pipeline.handler(s3_event(), None)

    fakes.s3.get_object.assert_not_called()
    fakes.textract.detect_document_text.assert_not_called()
    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_missing_model_alias_fails_before_any_aws_call(make_pipeline, monkeypatch, tmp_path):
    (tmp_path / "models.yaml").write_text(
        "inference_profile_prefix: eu\n"
        "aliases:\n"
        "  sonnet:\n"
        "    model_id: anthropic.claude-sonnet-5-5\n"
        "    max_tokens: 1024\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ENGINE_CONFIG_DIR", str(tmp_path))
    pipeline = make_pipeline()
    fakes = pipeline.fakes

    with pytest.raises(ValueError, match="unknown model alias 'haiku'"):
        pipeline.handler(s3_event(), None)

    fakes.s3.get_object.assert_not_called()
    fakes.table.put_item.assert_not_called()
