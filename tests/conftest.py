"""Shared fixtures: run the extraction pipeline with every AWS service faked.

No test here talks to AWS. S3, Textract, Bedrock, DynamoDB, SSM and the Slack
HTTP pool are replaced by in-memory fakes, so the tests pin down what the
pipeline does with a given OCR text and a given model answer.
"""

import importlib
import itertools
import io
import json
import shutil
import sys
import types
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfWriter

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKS_DIR = REPO_ROOT / "packs"
# Model aliases the tests describe (primary Claude Haiku 5.5), apart from the
# deployed src/config/models.yaml, which may use a fallback model.
TEST_MODELS_PATH = REPO_ROOT / "tests" / "fixtures" / "models.yaml"
REPO_PRICING_PATH = REPO_ROOT / "src" / "config" / "pricing.yaml"


def make_config_dir(target: Path) -> Path:
    """An engine config folder: the test models plus the repository prices."""
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy(TEST_MODELS_PATH, target / "models.yaml")
    shutil.copy(REPO_PRICING_PATH, target / "pricing.yaml")
    return target

ENV = {
    "AWS_REGION": "eu-central-1",
    "AWS_DEFAULT_REGION": "eu-central-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
    "PACK": "vat_invoice_eu",
    "STATUS_TABLE_NAME": "test-status-table",
    "PARQUET_BUCKET": "test-config-bucket",
    "PARQUET_PREFIX": "processed/parquet/",
    "DOCUMENT_RETENTION_DAYS": "30",
    # Safety net: a client the harness forgets to fake fails fast and offline,
    # never reaching a real endpoint or a local AWS profile.
    "AWS_ENDPOINT_URL": "http://127.0.0.1:9",
    "AWS_CONFIG_FILE": str(REPO_ROOT / "tests" / "no-such-aws-config"),
    "AWS_SHARED_CREDENTIALS_FILE": str(REPO_ROOT / "tests" / "no-such-aws-credentials"),
}

FIXED_TIMESTAMP = "2026-01-02T03:04:05.000006"
FIXED_EPOCH = 1767323045  # the same moment, in seconds since 1970 (UTC)
# The record's DynamoDB expiry: DOCUMENT_RETENTION_DAYS after processing.
EXPECTED_EXPIRES_AT = FIXED_EPOCH + 30 * 86400
FIXED_RUN_MS = 2000


def make_pdf(pages: int = 1) -> bytes:
    """A real PDF with blank pages, so the page count check reads it."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)  # A4 in points
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


ONE_PAGE_PDF = make_pdf(1)


def sqs_event(*s3_records, message_id="m-1"):
    """An SQS event with one message carrying an S3 notification."""
    body = {"Records": [{"s3": r} for r in s3_records]}
    return {"Records": [{"messageId": message_id, "body": json.dumps(body)}]}


def evidence_json(fields: dict) -> str:
    """The evidence column of the record for an answer made by answer_json."""
    return json.dumps(
        {name: {"page": 1, "quote": f"{name} on the invoice"} for name in fields}
    )


def answer_json(fields: dict) -> str:
    """A model answer in the shape the engine asks for: fields plus evidence."""
    evidence = {name: {"page": 1, "quote": f"{name} on the invoice"} for name in fields}
    return json.dumps({"fields": fields, "evidence": evidence})


class FakeAws:
    """In-memory stand-ins for the AWS clients the pipeline uses.

    Tests change the plain attributes (pdf_bytes, ocr_lines, model_text, ...)
    to shape what the fake services return.
    """

    def __init__(self):
        self.pdf_bytes = ONE_PAGE_PDF
        # Keys returned by the S3 list call of the batch limit check.
        self.listed_keys = []
        self.ocr_lines = ["Invoice INV-1001", "Total 122.00 EUR"]
        self.model_text = "{}"
        self.slack_url = "https://hooks.slack.test/T000/B000/XXXX"

        self.s3 = mock.Mock(name="s3")
        self.s3.get_object.side_effect = self._get_object
        self.s3.list_objects_v2.side_effect = lambda **kw: {
            "Contents": [{"Key": k} for k in self.listed_keys]
        }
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
        self.http.request.return_value = mock.Mock(status=200)

        # Parquet tables written by the store (the file is built in memory).
        self.parquet_tables = []

    # --- fake service calls -------------------------------------------------

    def _get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.pdf_bytes)}  # the uploaded document

    def _detect_document_text(self, Document):
        blocks = [{"BlockType": "PAGE"}]
        for line in self.ocr_lines:
            blocks.append({"BlockType": "LINE", "Text": line})
            blocks.append({"BlockType": "WORD", "Text": line.split()[0]})
        return {"DocumentMetadata": {"Pages": 1}, "Blocks": blocks}

    def _invoke_model(self, modelId, body, **kwargs):
        # Shaped like a Bedrock InvokeModel answer for Claude.
        payload = {
            "content": [{"type": "text", "text": self.model_text}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        }
        return {"body": io.BytesIO(json.dumps(payload).encode())}

    # --- fake Parquet writer -------------------------------------------------

    def write_table(self, table, where):
        self.parquet_tables.append(table)
        where.write(b"PAR1-fake")

    # --- helpers for assertions ---------------------------------------------

    def bedrock_request(self):
        """Return (modelId, decoded body) of the single Bedrock call."""
        call = self.bedrock.invoke_model.call_args
        return call.kwargs["modelId"], json.loads(call.kwargs["body"])


class Pipeline:
    """What the tests drive: the handler plus the pure helpers."""

    def __init__(self, fakes, handler, pack):
        self.fakes = fakes
        self.handler = handler
        self.pack = pack
        self.rules = pack.rules_module  # the pack's rules.py

    def validate_vat_format(self, vid, country):
        return self.rules.validate_vat_format(vid, country)

    def load_allowed_rates(self):
        return self.rules.allowed_rates(self.pack.reference["allowed_vat_rates"])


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
        "packs": importlib.import_module("engine.packs"),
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
    # store.pq is the real pyarrow.parquet module: this patch is global for the
    # duration of the test (monkeypatch restores it).
    monkeypatch.setattr(store.pq, "write_table", fakes.write_table)

    fixed_now = mock.Mock()
    fixed_now.isoformat.return_value = FIXED_TIMESTAMP
    fake_datetime = types.SimpleNamespace(
        datetime=types.SimpleNamespace(utcnow=lambda: fixed_now)
    )
    monkeypatch.setattr(m["worker"], "datetime", fake_datetime)
    # The handler runs for exactly FIXED_RUN_MS (Lambda time in the cost).
    clock = itertools.cycle([100.0, 100.0 + FIXED_RUN_MS / 1000])
    monkeypatch.setattr(
        m["worker"], "time",
        types.SimpleNamespace(time=lambda: FIXED_EPOCH, monotonic=lambda: next(clock)),
    )

    return Pipeline(
        fakes=fakes,
        handler=m["worker"].lambda_handler,
        pack=m["packs"].load_pack(ENV["PACK"]),
    )


def textract_packs_dir(tmp_path):
    """A copy of the repository packs where vat_invoice_eu uses "textract_claude".

    The characterization tests describe the Textract path of v3; tests of the
    pack's own extractor ("claude_pdf") use the repository packs directly.
    """
    target = tmp_path / "packs"
    shutil.copytree(PACKS_DIR, target, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = target / "vat_invoice_eu" / "pack.yaml"
    text = manifest.read_text(encoding="utf-8")
    assert "\nextractor: claude_pdf\n" in text
    manifest.write_text(
        text.replace("\nextractor: claude_pdf\n", "\nextractor: textract_claude\n"),
        encoding="utf-8",
    )
    return target


@pytest.fixture
def aws_env(monkeypatch, tmp_path):
    """Environment of the deployed Lambda, with dummy credentials and no profile."""
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("SLACK_PARAMETER_NAME", raising=False)
    # Test models (Haiku 5.5) and the repository prices.
    monkeypatch.setenv("ENGINE_CONFIG_DIR", str(make_config_dir(tmp_path / "config")))
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    # Characterization tests run the Textract path (see textract_packs_dir).
    monkeypatch.setenv("PACKS_DIR", str(textract_packs_dir(tmp_path)))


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
