"""The extraction Lambda with the vat_invoice_eu pack as shipped ("claude_pdf").

Claude reads the PDF directly, so Textract is never called, the stored record
has an empty ocr_text and the cost has no Textract part. Everything after
extraction (checks, DynamoDB, Parquet, Slack) is the same as on the Textract
path. Every AWS service is faked. The handler takes SQS messages (see
test_worker_queue.py for the queue behaviour).
"""

import base64
import hashlib
import io
import json
import os
import shutil
import types
from decimal import Decimal
from pathlib import Path

import pytest

from conftest import (
    EXPECTED_EXPIRES_AT,
    FIXED_TIMESTAMP,
    ONE_PAGE_PDF,
    PACKS_DIR,
    REPO_ROOT,
    TEST_MODELS_PATH,
    answer_json,
    evidence_json,
    sqs_event,
)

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
OK_RESPONSE = {"batchItemFailures": []}


def s3_event(key="raw/INV-1001.pdf", size=50_000, bucket="test-invoice-bucket"):
    return sqs_event({"bucket": {"name": bucket}, "object": {"key": key, "size": size}})


# Claude Haiku 5.5, 1,000 input + 100 output tokens: 0.000165 USD; no Textract;
# no Lambda context in tests. 0.000165 / 1.0678 = 0.00015452 EUR.
COST_EUR = 0.00015452


def usage(model=True):
    return {
        "model_id": "anthropic.claude-haiku-5-5" if model else None,
        "input_tokens": 1000 if model else 0,
        "output_tokens": 100 if model else 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "textract_pages": 0,
        "lambda_ms": 2000,
        "lambda_memory_mb": 0,
        "cost_usd": {
            "model": 0.000165 if model else 0.0,
            "textract": 0.0,
            "lambda": 0.0,
            "total": 0.000165 if model else 0.0,
        },
        "usd_per_eur": 1.0678,
        "exchange_rate_date": "2026-12-23",
        "price_dates": {"model": "2026-12-22", "textract": "2026-11-18", "lambda": "2026-12-10"},
    }


# DynamoDB-only columns, and batch_id, which is the Parquet folder name.
NOT_IN_PARQUET = ("ocr_text", "evidence", "expires_at", "content_hash", "state", "batch_id")


def record(**columns):
    base = {
        "document_id": "single/INV-1001",
        "batch_id": "single",
        "source_key": "raw/INV-1001.pdf",
        "pack": "vat_invoice_eu",
        "record_version": 4,
        "decision": "approved",
        "status": "PASS",
        "reason": "Passed",
        "reason_code": "",
        "country": "IT",
        "total_amount": 122.0,
        "currency": "EUR",
        "fields": json.dumps(VALID_IT),
        "cost_eur": COST_EUR,
        "usage": json.dumps(usage()),
        "timestamp": FIXED_TIMESTAMP,
        "ocr_text": "",
        "evidence": evidence_json(VALID_IT),
        "expires_at": EXPECTED_EXPIRES_AT,
        "content_hash": hashlib.sha256(ONE_PAGE_PDF).hexdigest(),
        "state": "done",
    }
    base.update(columns)
    return base


def as_dynamo(rec):
    return {
        k: (Decimal(str(v)) if isinstance(v, (float, int)) else v)
        for k, v in rec.items()
        if v is not None
    }


def stored_item(fakes):
    """The final record, written after the claim."""
    assert fakes.table.put_item.call_count == 2
    return fakes.table.put_item.call_args.kwargs["Item"]


def document_reads(fakes):
    """Reads of the uploaded document from S3."""
    return [c.kwargs for c in fakes.s3.get_object.call_args_list]


@pytest.fixture
def pipeline(make_pipeline, monkeypatch):
    monkeypatch.setenv("PACKS_DIR", str(PACKS_DIR))  # the repository packs, unchanged
    return make_pipeline()


def test_valid_invoice_passes_with_empty_ocr_text(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    item = stored_item(fakes)
    checks = json.loads(item.pop("checks"))
    assert [(c["rule"], c["outcome"]) for c in checks] == [
        ("vat_id_format", "passed"), ("vat_rate_allowed", "passed"),
        ("math_consistency", "passed"),
    ]
    assert item == as_dynamo(record())
    row = fakes.parquet_tables[0].to_pylist()[0]
    assert json.loads(row.pop("checks")) == checks
    assert row == {
        k: v for k, v in record().items() if k not in NOT_IN_PARQUET
    }
    fakes.textract.detect_document_text.assert_not_called()
    assert document_reads(fakes) == [{"Bucket": "test-invoice-bucket", "Key": "raw/INV-1001.pdf"}]


def test_bedrock_request_matches_golden(pipeline):
    """The PDF goes first as a base64 document block, then the instructions.

    Changed on purpose when evidence was added: the schema wraps the pack's
    fields with a page and a quote per field, and the prompt asks for them.
    """
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)

    pipeline.handler(s3_event(), None)

    model_id, body = fakes.bedrock_request()
    assert model_id == HAIKU_PROFILE_ID
    document, text = body["messages"][0]["content"]
    assert document["source"]["data"] == base64.b64encode(fakes.pdf_bytes).decode()
    assert text["type"] == "text"
    # The PDF bytes are checked above; the golden file holds a placeholder, so it
    # does not depend on how the test PDF is generated.
    document["source"]["data"] = "<the uploaded PDF, base64>"
    golden_path = GOLDEN_DIR / "bedrock_request_claude_pdf.json"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        golden_path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    assert body == json.loads(golden_path.read_text(encoding="utf-8"))


def test_rule_failure_is_stored_as_on_the_textract_path(pipeline):
    fakes = pipeline.fakes
    fakes.model_text = answer_json({**VALID_IT, "vat_rate": 0.19})

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["status"] == "FAIL"
    assert item["decision"] == "rejected"
    assert item["reason"] == "Invalid VAT rate 0.19 for country IT"


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", "{}"])
def test_unusable_model_answer_fails_the_invoice(pipeline, answer):
    fakes = pipeline.fakes
    fakes.model_text = answer

    response = pipeline.handler(s3_event(), None)

    assert response == OK_RESPONSE
    assert stored_item(fakes) == as_dynamo(
        record(
            country=None, total_amount=None, currency=None, fields=None,
            status="FAIL", reason="AI Extraction Failed", reason_code="extraction_failed",
            decision="review", checks="[]", evidence="{}",
        )
    )


def test_bedrock_error_fails_the_invoice(pipeline):
    fakes = pipeline.fakes
    fakes.bedrock.invoke_model.side_effect = RuntimeError("throttled")

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["reason"] == "AI Extraction Failed"
    assert item["cost_eur"] == 0  # no answer, no Textract, no Lambda context
    assert json.loads(item["usage"]) == usage(model=False)


def test_answer_cut_at_max_tokens_still_counts_its_tokens(pipeline):
    fakes = pipeline.fakes
    payload = {"content": [{"type": "text", "text": "{"}], "stop_reason": "max_tokens",
               "usage": {"input_tokens": 1000, "output_tokens": 100}}
    fakes.bedrock.invoke_model.side_effect = lambda **kw: {
        "body": io.BytesIO(json.dumps(payload).encode())
    }

    pipeline.handler(s3_event(), None)

    item = stored_item(fakes)
    assert item["decision"] == "review"
    assert item["cost_eur"] == Decimal(str(COST_EUR))
    assert json.loads(item["usage"]) == usage()


def test_lambda_time_and_memory_are_in_the_cost(pipeline):
    """512 MB for 2 s = 1 GB-second x 0.0000166667 + 0.0000002 per request
    = 0.0000168667 USD; with the model 0.0001818667 USD = 0.00017032 EUR."""
    fakes = pipeline.fakes
    fakes.model_text = answer_json(VALID_IT)
    context = types.SimpleNamespace(memory_limit_in_mb=512)

    pipeline.handler(s3_event(), context)

    item = stored_item(fakes)
    used = json.loads(item["usage"])
    assert used["lambda_memory_mb"] == 512
    assert used["cost_usd"]["lambda"] == 0.00001687
    assert item["cost_eur"] == Decimal("0.00017032")


def test_model_without_a_price_fails_before_any_aws_call(make_pipeline, monkeypatch, tmp_path):
    shutil.copy(TEST_MODELS_PATH, tmp_path / "models.yaml")
    pricing = (REPO_ROOT / "src" / "config" / "pricing.yaml").read_text(encoding="utf-8")
    (tmp_path / "pricing.yaml").write_text(
        pricing.replace("anthropic.claude-haiku-5-5:", "anthropic.claude-other:"),
        encoding="utf-8",
    )
    monkeypatch.setenv("ENGINE_CONFIG_DIR", str(tmp_path))
    pipeline = make_pipeline()
    fakes = pipeline.fakes

    with pytest.raises(ValueError, match="no price for model 'anthropic.claude-haiku-5-5'"):
        pipeline.handler(s3_event(), None)

    fakes.s3.get_object.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_document_read_error_fails_the_message_and_nothing_is_stored(pipeline):
    """Changed on purpose: a failed message (SQS retries it) instead of raised."""
    fakes = pipeline.fakes
    fakes.s3.get_object.side_effect = RuntimeError("s3 read failed")

    response = pipeline.handler(s3_event(), None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}

    fakes.bedrock.invoke_model.assert_not_called()
    fakes.table.put_item.assert_not_called()


def test_broken_pack_fails_before_any_aws_call(make_pipeline, monkeypatch, tmp_path):
    (tmp_path / "vat_invoice_eu").mkdir()
    (tmp_path / "vat_invoice_eu" / "pack.yaml").write_text(
        "name: vat_invoice_eu\nextractor: bda\nmodel_alias: haiku\n"
        "system_prompt: x\nrules: []\n",
        encoding="utf-8",
    )
    pipeline = make_pipeline()  # helpers come from the repository pack
    monkeypatch.setenv("PACKS_DIR", str(tmp_path))  # the handler loads the broken one
    fakes = pipeline.fakes

    with pytest.raises(ValueError, match="extractor must be one of"):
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
