"""Unit tests for the LLM gateway. Bedrock is faked; no AWS call is made."""

import base64
import io
import json
import logging
from unittest import mock

import pytest
import yaml
from botocore.exceptions import ClientError

from conftest import REPO_ROOT
from engine import llm_gateway as gw

# Test models (primary Claude Haiku 5.5); the deployed choice is checked apart.
CONFIG_DIR = REPO_ROOT / "tests" / "fixtures"
REPO_CONFIG_DIR = REPO_ROOT / "src" / "config"

SCHEMA = {
    "type": "object",
    "properties": {"total": {"type": "number"}, "currency": {"type": "string"}},
    "required": ["total", "currency"],
    "additionalProperties": False,
}


def fake_client(payload):
    client = mock.Mock(name="bedrock-runtime")
    client.invoke_model.side_effect = lambda **kw: {
        "body": io.BytesIO(json.dumps(payload).encode())
    }
    return client


def answer(text='{"total": 122.0, "currency": "EUR"}', stop_reason="end_turn", **usage):
    return {
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop_reason,
        "usage": {"input_tokens": 1500, "output_tokens": 120, **usage},
    }


def write_models(tmp_path, data):
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


# --- configuration ----------------------------------------------------------------


def test_repository_models_yaml_uses_eu_profiles_and_chosen_models():
    """The deployed choice: "haiku" uses the Claude Haiku 4.5 fallback until the
    account has access to Claude Haiku 5.5 (kept ready as "haiku_5_5")."""
    models = gw.load_models(REPO_CONFIG_DIR / "models.yaml")

    assert models["haiku"].inference_profile_id == (
        "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
    )
    assert models["haiku"].temperature == 0
    assert models["haiku"].effort is None
    assert models["haiku_5_5"].inference_profile_id == "eu.anthropic.claude-haiku-5-5"
    assert models["haiku_5_5"].effort == "low"
    assert models["haiku_5_5"].temperature is None
    assert models["sonnet"].inference_profile_id == "eu.anthropic.claude-sonnet-5-5"
    assert models["sonnet"].temperature is None
    assert (
        models["haiku_4_5"].inference_profile_id
        == "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
    )
    assert models["haiku_4_5"].effort is None
    assert all(m.inference_profile_id.startswith("eu.") for m in models.values())


def test_every_configured_model_has_a_dated_price():
    models = gw.load_models(REPO_CONFIG_DIR / "models.yaml")
    with open(REPO_CONFIG_DIR / "pricing.yaml", encoding="utf-8") as f:
        pricing = yaml.safe_load(f)

    assert pricing["price_list_publication_date"]
    assert pricing["retrieved"]
    assert pricing["source"]
    for model in models.values():
        prices = pricing["models"][model.model_id]["standard"]
        assert prices["input"] > 0 and prices["output"] > 0
    haiku_55 = pricing["models"]["anthropic.claude-haiku-5-5"]
    assert haiku_55["long_context_threshold_tokens"] == 100000
    assert haiku_55["long_context"]["input"] > haiku_55["standard"]["input"]


@pytest.mark.parametrize(
    "data, message",
    [
        ({"inference_profile_prefix": "global", "aliases": {}}, "inference_profile_prefix"),
        ({"inference_profile_prefix": "us", "aliases": {}}, "inference_profile_prefix"),
        ({"aliases": {"haiku": {"model_id": "m", "max_tokens": 10}}}, "inference_profile_prefix"),
        ({"inference_profile_prefix": "eu", "aliases": {}}, "no aliases"),
        ({"inference_profile_prefix": "eu", "aliases": {"a": "haiku"}}, "mapping"),
        (
            {"inference_profile_prefix": "eu",
             "aliases": {"a": {"model_id": "m", "max_tokens": True}}},
            "max_tokens",
        ),
        (
            {"inference_profile_prefix": "eu",
             "aliases": {"a": {"model_id": "m", "max_tokens": 10, "temperature": "zero"}}},
            "temperature",
        ),
        ({"inference_profile_prefix": "eu", "aliases": {"a": {"max_tokens": 10}}}, "model_id"),
        ({"inference_profile_prefix": "eu", "aliases": {"a": {"model_id": "m"}}}, "max_tokens"),
        (
            {"inference_profile_prefix": "eu",
             "aliases": {"a": {"model_id": "m", "max_tokens": 0}}},
            "max_tokens",
        ),
        (
            {"inference_profile_prefix": "eu",
             "aliases": {"a": {"model_id": "m", "max_tokens": 10, "effort": "max"}}},
            "effort",
        ),
        (
            {"inference_profile_prefix": "eu",
             "aliases": {"a": {"model_id": "m", "max_tokens": 10, "effort": "low",
                               "temperature": 0}}},
            "not both",
        ),
    ],
)
def test_invalid_models_yaml_is_rejected(tmp_path, data, message):
    with pytest.raises(gw.ModelConfigError, match=message):
        gw.load_models(write_models(tmp_path, data))


def test_empty_models_yaml_is_rejected(tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text("", encoding="utf-8")
    with pytest.raises(gw.ModelConfigError, match="mapping"):
        gw.load_models(path)


def test_unknown_alias_is_rejected():
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=fake_client(answer()))
    with pytest.raises(gw.ModelConfigError, match="unknown model alias 'opus'"):
        gateway.extract("opus", system="s", prompt="p", schema=SCHEMA)


# --- request body -----------------------------------------------------------------


def test_request_for_haiku_5_5_has_schema_and_effort_and_no_sampling():
    model = gw.load_models(CONFIG_DIR / "models.yaml")["haiku"]

    body = gw.build_request(model, system="You extract invoices.", prompt="Read this.",
                            schema=SCHEMA)

    assert body == {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 4096,
        "system": "You extract invoices.",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "Read this."}]}],
        "output_config": {
            "format": {"type": "json_schema", "schema": SCHEMA},
            "effort": "low",
        },
    }


def test_request_for_haiku_4_5_has_temperature_and_no_effort():
    model = gw.load_models(CONFIG_DIR / "models.yaml")["haiku_4_5"]

    body = gw.build_request(model, system="s", prompt="p", schema=SCHEMA)

    assert body["temperature"] == 0
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}


def test_pdf_goes_first_as_base64_document():
    model = gw.load_models(CONFIG_DIR / "models.yaml")["haiku"]
    pdf = b"%PDF-1.7\n" + bytes(range(256)) * 50

    body = gw.build_request(model, system="s", prompt="Extract the fields.", schema=SCHEMA,
                            pdf_bytes=pdf)

    content = body["messages"][0]["content"]
    assert [block["type"] for block in content] == ["document", "text"]
    source = content[0]["source"]
    assert source["type"] == "base64"
    assert source["media_type"] == "application/pdf"
    assert "\n" not in source["data"]
    assert base64.b64decode(source["data"]) == pdf


# --- calls and answers ------------------------------------------------------------


def test_extract_returns_data_usage_and_model_metadata():
    client = fake_client(answer(cache_read_input_tokens=1000))
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=client)

    result = gateway.extract("haiku", system="s", prompt="p", schema=SCHEMA,
                             pdf_bytes=b"%PDF-1.7")

    assert result.data == {"total": 122.0, "currency": "EUR"}
    assert result.model_alias == "haiku"
    assert result.model_id == "anthropic.claude-haiku-5-5"
    assert result.inference_profile_id == "eu.anthropic.claude-haiku-5-5"
    assert result.usage == gw.Usage(
        input_tokens=1500, output_tokens=120, cache_read_input_tokens=1000,
        cache_creation_input_tokens=0,
    )
    assert result.stop_reason == "end_turn"
    assert result.latency_ms >= 0

    call = client.invoke_model.call_args.kwargs
    assert call["modelId"] == "eu.anthropic.claude-haiku-5-5"
    assert call["contentType"] == "application/json"
    assert call["accept"] == "application/json"
    model = gateway.model("haiku")
    assert json.loads(call["body"]) == gw.build_request(
        model, system="s", prompt="p", schema=SCHEMA, pdf_bytes=b"%PDF-1.7"
    )


def test_fallback_to_haiku_4_5_needs_only_a_models_yaml_change(tmp_path):
    """The 'haiku' alias can point to Haiku 4.5 without code changes."""
    with open(CONFIG_DIR / "models.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    data["aliases"]["haiku"] = dict(data["aliases"]["haiku_4_5"])
    config = tmp_path / "config"
    config.mkdir()
    write_models(config, data)
    client = fake_client(answer())

    gw.LlmGateway.from_config(config, client=client).extract(
        "haiku", system="s", prompt="p", schema=SCHEMA
    )

    call = client.invoke_model.call_args.kwargs
    assert call["modelId"] == "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
    body = json.loads(call["body"])
    assert body["temperature"] == 0
    assert "effort" not in body["output_config"]


def test_text_split_over_several_blocks_is_joined():
    payload = answer()
    payload["content"] = [
        {"type": "text", "text": '{"total": 1'},
        {"type": "text", "text": '22.0, "currency": "EUR"}'},
    ]
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=fake_client(payload))

    result = gateway.extract("haiku", system="s", prompt="p", schema=SCHEMA)

    assert result.data == {"total": 122.0, "currency": "EUR"}


def test_missing_usage_fields_count_as_zero():
    payload = answer()
    payload["usage"] = {"input_tokens": 10}
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=fake_client(payload))

    result = gateway.extract("haiku", system="s", prompt="p", schema=SCHEMA)

    assert result.usage == gw.Usage(input_tokens=10)


@pytest.mark.parametrize(
    "payload, error, message",
    [
        (answer(stop_reason="refusal"), gw.ModelRefusedError, "declined"),
        (answer(text='{"total": 1', stop_reason="max_tokens"), gw.OutputTruncatedError,
         "max_tokens"),
        ({"content": [{"type": "thinking", "thinking": ""}], "stop_reason": "end_turn",
          "usage": {}}, gw.InvalidOutputError, "no text block"),
        (answer(text="not json"), gw.InvalidOutputError, "not valid JSON"),
        (answer(text="[1, 2]"), gw.InvalidOutputError, "not an object"),
    ],
)
def test_unusable_answers_raise_clear_errors(payload, error, message):
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=fake_client(payload))

    with pytest.raises(error, match=message) as err:
        gateway.extract("haiku", system="s", prompt="p", schema=SCHEMA)
    assert issubclass(error, gw.LlmError)
    # The model answered: its tokens are kept for the cost per document.
    assert err.value.model_id == "anthropic.claude-haiku-5-5"
    expected = gw.read_usage(payload)
    assert err.value.usage == expected


def test_bedrock_errors_are_raised_unchanged_after_botocore_retries():
    client = mock.Mock()
    client.invoke_model.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "no model access"}},
        "InvokeModel",
    )
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=client)

    with pytest.raises(ClientError, match="AccessDeniedException"):
        gateway.extract("haiku", system="s", prompt="p", schema=SCHEMA)


def test_logs_contain_metadata_but_no_document_content(caplog):
    gateway = gw.LlmGateway.from_config(CONFIG_DIR, client=fake_client(answer()))

    with caplog.at_level(logging.INFO, logger="engine.llm_gateway"):
        gateway.extract("haiku", system="s", prompt="SECRET-PROMPT-TEXT", schema=SCHEMA,
                        pdf_bytes=b"%PDF-SECRET")

    assert "eu.anthropic.claude-haiku-5-5" in caplog.text
    assert "input_tokens=1500" in caplog.text
    assert "SECRET" not in caplog.text
    assert "122.0" not in caplog.text


# --- AWS client and config location --------------------------------------------------


def test_llm_client_uses_stack_region_and_standard_retries(aws_env):
    from engine import aws

    aws.llm_runtime.cache_clear()
    aws.get_settings.cache_clear()
    try:
        client = aws.llm_runtime()

        assert client.meta.region_name == "eu-central-1"
        assert client.meta.config.retries == {"mode": "standard", "total_max_attempts": 3}
        assert client.meta.config.read_timeout == 50
    finally:
        aws.llm_runtime.cache_clear()
        aws.get_settings.cache_clear()


def test_config_dir_defaults_to_repository_config_and_can_be_overridden(monkeypatch, tmp_path):
    from engine.config import config_dir

    monkeypatch.delenv("ENGINE_CONFIG_DIR", raising=False)
    assert config_dir() == REPO_CONFIG_DIR
    monkeypatch.setenv("ENGINE_CONFIG_DIR", str(tmp_path))
    assert config_dir() == tmp_path
