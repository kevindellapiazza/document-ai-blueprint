"""Shared fixtures: run the extraction pipeline with every AWS service faked.

No test here talks to AWS. S3, Textract, Bedrock, DynamoDB, SSM and the Slack
HTTP pool are replaced by in-memory fakes, so the tests pin down what the
pipeline does with a given OCR text and a given model answer.
"""

import importlib
import io
import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RATES_CSV = REPO_ROOT / "packs" / "vat_invoice_eu" / "reference" / "allowed-vat-rates.csv"

ENV = {
    "AWS_REGION": "eu-central-1",
    "AWS_DEFAULT_REGION": "eu-central-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
    # The characterization tests describe the Textract path; tests of the default
    # "claude_pdf" path set EXTRACTOR themselves.
    "EXTRACTOR": "textract_claude",
    "STATUS_TABLE_NAME": "test-status-table",
    "CONFIG_BUCKET": "test-config-bucket",
    "CONFIG_FILE_KEY": "config/allowed-vat-rates.csv",
    "PARQUET_BUCKET": "test-config-bucket",
    "PARQUET_PREFIX": "processed/parquet/",
    # Safety net: a client the harness forgets to fake fails fast and offline,
    # never reaching a real endpoint or a local AWS profile.
    "AWS_ENDPOINT_URL": "http://127.0.0.1:9",
    "AWS_CONFIG_FILE": str(REPO_ROOT / "tests" / "no-such-aws-config"),
    "AWS_SHARED_CREDENTIALS_FILE": str(REPO_ROOT / "tests" / "no-such-aws-credentials"),
}

FIXED_TIMESTAMP = "2026-01-02T03:04:05.000006"


class FakeAws:
    """In-memory stand-ins for the AWS clients the pipeline uses.

    Tests change the plain attributes (pdf_header, ocr_lines, model_text, ...)
    to shape what the fake services return.
    """

    def __init__(self):
        self.pdf_header = b"%PDF-"
        self.pdf_bytes = b"%PDF-1.7 fake invoice"
        self.ocr_lines = ["Invoice INV-1001", "Total 122.00 EUR"]
        self.model_text = "{}"
        self.slack_url = "https://hooks.slack.test/T000/B000/XXXX"
        self.rates_csv = RATES_CSV.read_bytes()

        self.s3 = mock.Mock(name="s3")
        self.s3.get_object.side_effect = self._get_object
        self.textract = mock.Mock(name="textract")
        self.textract.detect_document_text.side_effect = self._detect_document_text
        self.bedrock = mock.Mock(name="bedrock")
        self.bedrock.invoke_model.side_effect = self._invoke_model
        self.table = mock.Mock(name="table")
        self.ssm = mock.Mock(name="ssm")
        self.ssm.get_parameter.side_effect = lambda **kw: {
            "Parameter": {"Value": self.slack_url}
        }
        self.http = mock.Mock(name="http_pool")

        # Parquet files written to the Lambda's /tmp, kept in memory.
        self.tmp_files = {}
        self.parquet_tables = []

    # --- fake service calls -------------------------------------------------

    def _get_object(self, Bucket, Key, Range=None):
        if Range is not None:
            return {"Body": io.BytesIO(self.pdf_header)}
        if Key == ENV["CONFIG_FILE_KEY"]:
            return {"Body": io.BytesIO(self.rates_csv)}
        return {"Body": io.BytesIO(self.pdf_bytes)}  # the uploaded document

    def _detect_document_text(self, Document):
        blocks = [{"BlockType": "PAGE"}]
        for line in self.ocr_lines:
            blocks.append({"BlockType": "LINE", "Text": line})
            blocks.append({"BlockType": "WORD", "Text": line.split()[0]})
        return {"Blocks": blocks}

    def _invoke_model(self, modelId, body, **kwargs):
        # Shaped like a Bedrock InvokeModel answer for Claude.
        payload = {
            "content": [{"type": "text", "text": self.model_text}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        }
        return {"body": io.BytesIO(json.dumps(payload).encode())}

    # --- fake /tmp file system for the Parquet writer -----------------------

    def write_table(self, table, path):
        self.parquet_tables.append(table)
        self.tmp_files[path] = b"PAR1-fake"

    def open(self, path, mode="r"):
        return io.BytesIO(self.tmp_files[path])

    def remove(self, path):
        del self.tmp_files[path]

    # --- helpers for assertions ---------------------------------------------

    def bedrock_request(self):
        """Return (modelId, decoded body) of the single Bedrock call."""
        call = self.bedrock.invoke_model.call_args
        return call.kwargs["modelId"], json.loads(call.kwargs["body"])


class Pipeline:
    """What the tests drive: the handler plus the pure helpers."""

    def __init__(self, fakes, handler, validate_vat_format, load_allowed_rates, is_valid_pdf):
        self.fakes = fakes
        self.handler = handler
        self.validate_vat_format = validate_vat_format
        self.load_allowed_rates = load_allowed_rates
        self.is_valid_pdf = is_valid_pdf


def _fresh_engine():
    """Drop every imported engine module so each test starts from a cold
    container: settings, AWS clients and caches (rates, Slack URL) are reset."""
    for name in list(sys.modules):
        if name == "engine" or name.startswith("engine."):
            del sys.modules[name]
    return {
        "aws": importlib.import_module("engine.aws"),
        "worker": importlib.import_module("engine.worker"),
        "store": importlib.import_module("engine.store"),
        "notify": importlib.import_module("engine.notify"),
        "rules": importlib.import_module("engine.validate.rules"),
        "reference": importlib.import_module("engine.validate.reference"),
        "ingestion": importlib.import_module("engine.ingestion"),
    }


def _load_pipeline(monkeypatch, fakes):
    """Import a fresh copy of the engine and wire in the fakes."""
    m = _fresh_engine()

    aws = m["aws"]
    monkeypatch.setattr(aws, "s3", lambda: fakes.s3)
    monkeypatch.setattr(aws, "textract", lambda: fakes.textract)
    monkeypatch.setattr(aws, "llm_runtime", lambda: fakes.bedrock)
    monkeypatch.setattr(aws, "status_table", lambda: fakes.table)
    monkeypatch.setattr(aws, "ssm", lambda: fakes.ssm)
    monkeypatch.setattr(m["notify"], "HTTP_POOL", fakes.http)

    store = m["store"]
    # store.pq and store.os are the real pyarrow.parquet and os modules: these two
    # patches are global for the duration of the test (monkeypatch restores them).
    monkeypatch.setattr(store.pq, "write_table", fakes.write_table)
    monkeypatch.setattr(store, "open", fakes.open, raising=False)
    monkeypatch.setattr(store.os, "remove", fakes.remove)

    fixed_now = mock.Mock()
    fixed_now.isoformat.return_value = FIXED_TIMESTAMP
    fake_datetime = types.SimpleNamespace(
        datetime=types.SimpleNamespace(utcnow=lambda: fixed_now)
    )
    monkeypatch.setattr(m["worker"], "datetime", fake_datetime)

    return Pipeline(
        fakes=fakes,
        handler=m["worker"].lambda_handler,
        validate_vat_format=m["rules"].validate_vat_format,
        load_allowed_rates=m["reference"].load_allowed_rates,
        is_valid_pdf=m["ingestion"].is_valid_pdf,
    )


@pytest.fixture
def aws_env(monkeypatch):
    """Environment of the deployed Lambda, with dummy credentials and no profile."""
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("SLACK_PARAMETER_NAME", raising=False)
    monkeypatch.delenv("ENGINE_CONFIG_DIR", raising=False)  # always the repo's config/
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def fakes():
    return FakeAws()


@pytest.fixture
def make_pipeline(aws_env, monkeypatch, fakes):
    """Factory, so a test can set extra environment variables before the import."""

    def factory():
        return _load_pipeline(monkeypatch, fakes)

    return factory


@pytest.fixture
def pipeline(make_pipeline):
    return make_pipeline()
