"""Unit tests for the extractor interface, the registry and both extractors.

The LLM gateway and the AWS clients are faked; no AWS call is made.
"""

import importlib
from unittest import mock

import pytest

PDF = b"%PDF-1.7 test"
FIELDS = {
    "supplier_vat_id": "IT01234567890",
    "vat_rate": 0.22,
    "vat_amount": 22.0,
    "net_total": 100.0,
    "total_amount": 122.0,
    "currency": "EUR",
    "country": "IT",
}


@pytest.fixture
def m(aws_env):
    """Engine modules, imported fresh (other tests drop them from sys.modules)."""
    names = ["base", "registry", "claude_pdf", "textract_claude"]
    mods = {n: importlib.import_module(f"engine.extract.{n}") for n in names}
    mods["gw"] = importlib.import_module("engine.llm_gateway")
    return mods


@pytest.fixture
def gateway(m):
    gw = m["gw"]
    fake = mock.Mock(name="gateway")
    fake.extract.return_value = gw.LlmResult(
        data=dict(FIELDS),
        model_alias="haiku",
        model_id="anthropic.claude-haiku-5-5",
        inference_profile_id="eu.anthropic.claude-haiku-5-5",
        usage=gw.Usage(input_tokens=1000, output_tokens=100),
        stop_reason="end_turn",
        latency_ms=1200,
    )
    return fake


@pytest.fixture
def task(m):
    return m["base"].ExtractionTask(
        system="sys", instructions="Extract the fields.", schema={"type": "object"},
        model_alias="haiku",
    )


@pytest.fixture
def s3(m, monkeypatch):
    fake = mock.Mock(name="s3")
    fake.get_object.side_effect = lambda **kw: {"Body": mock.Mock(read=lambda: PDF)}
    monkeypatch.setattr(m["base"].aws, "s3", lambda: fake)
    return fake


@pytest.fixture
def textract(m, monkeypatch):
    fake = mock.Mock(name="textract")
    fake.detect_document_text.return_value = {
        "Blocks": [
            {"BlockType": "PAGE"},
            {"BlockType": "LINE", "Text": "Invoice 1"},
            {"BlockType": "WORD", "Text": "Invoice"},
            {"BlockType": "LINE", "Text": "Total 122.00 EUR"},
        ]
    }
    monkeypatch.setattr(m["textract_claude"].aws, "textract", lambda: fake)
    return fake


def doc(m, **kw):
    return m["base"].SourceDocument(bucket="b", key="raw/x.pdf", **kw)


# --- registry ---------------------------------------------------------------------


def test_default_extractor_is_claude_pdf(m):
    assert m["registry"].DEFAULT_EXTRACTOR == "claude_pdf"
    assert set(m["registry"].EXTRACTOR_NAMES) == {"claude_pdf", "textract_claude"}


@pytest.mark.parametrize("name", ["claude_pdf", "textract_claude"])
def test_registry_returns_the_named_extractor(m, gateway, name):
    extractor = m["registry"].get_extractor(name, gateway)
    assert extractor.name == name


@pytest.mark.parametrize("name", ["bda", "", "Claude_PDF"])
def test_unknown_extractor_name_is_rejected(m, gateway, name):
    with pytest.raises(m["registry"].UnknownExtractorError):
        m["registry"].get_extractor(name, gateway)


# --- preprocessing ----------------------------------------------------------------


def test_preprocessing_with_no_steps_returns_the_same_document(m):
    d = doc(m)
    assert m["base"].preprocess(d) is d
    assert m["base"].preprocess(d, ()) is d


def test_preprocessing_steps_run_in_order(m):
    base = m["base"]

    def add(suffix):
        return lambda d: base.SourceDocument(d.bucket, d.key, (d.content or b"") + suffix)

    out = base.preprocess(doc(m), [add(b"1"), add(b"2")])
    assert out.content == b"12"


# --- same result shape --------------------------------------------------------------


@pytest.mark.parametrize("name", ["claude_pdf", "textract_claude"])
def test_both_extractors_return_the_same_result_shape(m, gateway, task, s3, textract, name):
    result = m["registry"].get_extractor(name, gateway).extract(doc(m), task)

    assert isinstance(result, m["base"].ExtractionResult)
    assert result.extractor == name
    assert result.fields == FIELDS
    assert result.llm is gateway.extract.return_value
    assert result.llm.usage.input_tokens == 1000


# --- claude_pdf ---------------------------------------------------------------------


def test_claude_pdf_sends_the_pdf_from_s3_with_schema_and_alias(m, gateway, task, s3, textract):
    result = m["claude_pdf"].ClaudePdfExtractor(gateway).extract(doc(m), task)

    s3.get_object.assert_called_once_with(Bucket="b", Key="raw/x.pdf")
    gateway.extract.assert_called_once_with(
        "haiku", system="sys", prompt="Extract the fields.", schema={"type": "object"},
        pdf_bytes=PDF,
    )
    textract.detect_document_text.assert_not_called()
    assert result.text is None


def test_claude_pdf_uses_preprocessed_bytes_without_reading_s3(m, gateway, task, s3):
    m["claude_pdf"].ClaudePdfExtractor(gateway).extract(doc(m, content=b"%PDF-new"), task)

    s3.get_object.assert_not_called()
    assert gateway.extract.call_args.kwargs["pdf_bytes"] == b"%PDF-new"


def test_claude_pdf_wraps_model_errors(m, gateway, task, s3):
    error = m["gw"].InvalidOutputError("not json")
    error.model_id = "anthropic.claude-haiku-5-5"
    error.usage = m["gw"].Usage(input_tokens=1000, output_tokens=100)
    gateway.extract.side_effect = error

    with pytest.raises(m["base"].ExtractionError) as err:
        m["claude_pdf"].ClaudePdfExtractor(gateway).extract(doc(m), task)
    assert err.value.text is None
    # The tokens of the unusable answer are kept for the cost.
    assert err.value.model_id == "anthropic.claude-haiku-5-5"
    assert err.value.usage == m["gw"].Usage(input_tokens=1000, output_tokens=100)
    assert err.value.textract_pages == 0


def test_claude_pdf_bills_no_textract_pages(m, gateway, task, s3):
    result = m["claude_pdf"].ClaudePdfExtractor(gateway).extract(doc(m), task)
    assert result.textract_pages == 0


def test_claude_pdf_lets_s3_errors_through(m, gateway, task, s3):
    s3.get_object.side_effect = RuntimeError("s3 down")

    with pytest.raises(RuntimeError, match="s3 down"):
        m["claude_pdf"].ClaudePdfExtractor(gateway).extract(doc(m), task)
    gateway.extract.assert_not_called()


# --- textract_claude ------------------------------------------------------------------


def test_textract_claude_sends_the_ocr_text(m, gateway, task, s3, textract):
    result = m["textract_claude"].TextractClaudeExtractor(gateway).extract(doc(m), task)

    textract.detect_document_text.assert_called_once_with(
        Document={"S3Object": {"Bucket": "b", "Name": "raw/x.pdf"}}
    )
    s3.get_object.assert_not_called()
    kwargs = gateway.extract.call_args.kwargs
    assert gateway.extract.call_args.args == ("haiku",)
    assert kwargs["prompt"] == (
        "Extract the fields.\n"
        "<text_to_analyze>\nInvoice 1\nTotal 122.00 EUR\n</text_to_analyze>\n"
    )
    assert "pdf_bytes" not in kwargs
    assert result.text == "Invoice 1\nTotal 122.00 EUR"
    assert result.textract_pages == 1  # no page count in the answer: billed as one


def test_textract_claude_reports_the_pages_textract_counted(m, gateway, task, textract):
    textract.detect_document_text.return_value = {
        "DocumentMetadata": {"Pages": 1},
        "Blocks": [{"BlockType": "LINE", "Text": "Invoice 1"}],
    }
    result = m["textract_claude"].TextractClaudeExtractor(gateway).extract(doc(m), task)
    assert result.textract_pages == 1


def test_textract_claude_reads_preprocessed_bytes(m, gateway, task, textract):
    m["textract_claude"].TextractClaudeExtractor(gateway).extract(
        doc(m, content=b"%PDF-new"), task
    )

    textract.detect_document_text.assert_called_once_with(Document={"Bytes": b"%PDF-new"})


def test_textract_claude_keeps_the_text_when_the_model_fails(m, gateway, task, textract):
    gateway.extract.side_effect = RuntimeError("throttled")

    with pytest.raises(m["base"].ExtractionError) as err:
        m["textract_claude"].TextractClaudeExtractor(gateway).extract(doc(m), task)
    assert err.value.text == "Invoice 1\nTotal 122.00 EUR"
    assert err.value.textract_pages == 1  # Textract was paid even though the model failed
    assert err.value.usage is None  # no answer: no tokens known


def test_textract_claude_lets_ocr_errors_through(m, gateway, task, textract):
    textract.detect_document_text.side_effect = RuntimeError("textract down")

    with pytest.raises(RuntimeError, match="textract down"):
        m["textract_claude"].TextractClaudeExtractor(gateway).extract(doc(m), task)
    gateway.extract.assert_not_called()
