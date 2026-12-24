"""LLM gateway: the only place where the engine calls Claude.

- Model aliases ("haiku", "sonnet", ...) come from src/config/models.yaml; model IDs live
  only there.
- Calls go through Bedrock InvokeModel and an EU inference profile, so processing
  stays in EU regions.
- The answer is constrained to a JSON schema with structured outputs, so the text
  the model returns always parses as JSON matching that schema.
- Input can be text, a PDF, or both.
- Throttling and transient errors are retried by botocore (standard retry mode).
- Every result carries the token usage, for the cost per document.
"""

import base64
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

from engine import aws

logger = logging.getLogger(__name__)

# Request body version for Claude on Bedrock InvokeModel.
BEDROCK_ANTHROPIC_VERSION = "bedrock-2023-05-31"
ALLOWED_PROFILE_PREFIXES = {"eu"}  # EU processing only
ALLOWED_EFFORT = {"low", "medium", "high"}


class LlmError(Exception):
    """The model call did not produce usable data.

    When the model answered (for example an answer cut at max_tokens), the gateway
    sets model_id and usage, so the tokens are still counted in the cost."""

    model_id: str | None = None
    usage: "Usage | None" = None


class ModelRefusedError(LlmError):
    """The model declined the request (stop_reason "refusal")."""


class OutputTruncatedError(LlmError):
    """The answer hit max_tokens before the JSON was complete."""


class InvalidOutputError(LlmError):
    """The answer has no text block or the text is not valid JSON."""


class ModelConfigError(ValueError):
    """src/config/models.yaml is missing an alias or has an invalid value."""


@dataclass(frozen=True)
class ModelConfig:
    alias: str
    model_id: str
    inference_profile_id: str
    max_tokens: int
    effort: str | None = None
    temperature: float | None = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True)
class LlmResult:
    data: dict
    model_alias: str
    model_id: str
    inference_profile_id: str
    usage: Usage
    stop_reason: str
    latency_ms: int


def load_models(path: Path) -> dict[str, ModelConfig]:
    """Read and check src/config/models.yaml. Returns the models by alias."""
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        raise ModelConfigError(f"{path} must contain a mapping")

    prefix = raw.get("inference_profile_prefix")
    if prefix not in ALLOWED_PROFILE_PREFIXES:
        raise ModelConfigError(
            f"inference_profile_prefix must be one of {sorted(ALLOWED_PROFILE_PREFIXES)}, "
            f"got {prefix!r}"
        )

    models = {
        alias: _model_config(alias, entry, prefix)
        for alias, entry in (raw.get("aliases") or {}).items()
    }
    if not models:
        raise ModelConfigError("no aliases defined")
    return models


def _model_config(alias: str, entry, prefix: str) -> ModelConfig:
    """Check the settings of one alias in models.yaml."""
    if not isinstance(entry, dict):
        raise ModelConfigError(f"alias {alias!r}: expected a mapping of settings")
    model_id = entry.get("model_id")
    max_tokens = entry.get("max_tokens")
    effort = entry.get("effort")
    temperature = entry.get("temperature")
    if not model_id or not isinstance(model_id, str):
        raise ModelConfigError(f"alias {alias!r}: model_id is required")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
        raise ModelConfigError(f"alias {alias!r}: max_tokens must be a positive integer")
    if effort is not None and effort not in ALLOWED_EFFORT:
        raise ModelConfigError(
            f"alias {alias!r}: effort must be one of {sorted(ALLOWED_EFFORT)}"
        )
    if temperature is not None and (
        isinstance(temperature, bool) or not isinstance(temperature, (int, float))
    ):
        raise ModelConfigError(f"alias {alias!r}: temperature must be a number")
    if effort is not None and temperature is not None:
        raise ModelConfigError(
            f"alias {alias!r}: set either effort (newer models) or temperature "
            "(Claude Haiku 4.5), not both"
        )
    return ModelConfig(
        alias=alias,
        model_id=model_id,
        inference_profile_id=f"{prefix}.{model_id}",
        max_tokens=max_tokens,
        effort=effort,
        temperature=temperature,
    )


def build_request(
    model: ModelConfig,
    *,
    system: str,
    prompt: str,
    schema: dict,
    pdf_bytes: bytes | None = None,
) -> dict:
    """Build the InvokeModel request body for one structured-output call."""
    content = []
    if pdf_bytes is not None:
        # The document goes before the text instructions.
        content.append({
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": base64.b64encode(pdf_bytes).decode("ascii"),
            },
        })
    content.append({"type": "text", "text": prompt})

    output_config = {"format": {"type": "json_schema", "schema": schema}}
    if model.effort is not None:
        output_config["effort"] = model.effort

    body = {
        "anthropic_version": BEDROCK_ANTHROPIC_VERSION,
        "max_tokens": model.max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": content}],
        "output_config": output_config,
    }
    if model.temperature is not None:
        body["temperature"] = model.temperature
    return body


def read_usage(payload: dict) -> Usage:
    """Token usage of a decoded InvokeModel response body (0 when missing)."""
    raw_usage = payload.get("usage") or {}
    return Usage(
        input_tokens=raw_usage.get("input_tokens") or 0,
        output_tokens=raw_usage.get("output_tokens") or 0,
        cache_read_input_tokens=raw_usage.get("cache_read_input_tokens") or 0,
        cache_creation_input_tokens=raw_usage.get("cache_creation_input_tokens") or 0,
    )


def parse_response(payload: dict) -> tuple[dict, Usage, str]:
    """Return (data, usage, stop_reason) from a decoded InvokeModel response body."""
    usage = read_usage(payload)
    stop_reason = payload.get("stop_reason") or ""

    if stop_reason == "refusal":
        raise ModelRefusedError("the model declined the request")
    if stop_reason == "max_tokens":
        raise OutputTruncatedError(
            f"answer cut at max_tokens after {usage.output_tokens} output tokens"
        )

    # Newer models can start with thinking blocks: read the text block by type.
    texts = [
        block.get("text", "")
        for block in payload.get("content") or []
        if block.get("type") == "text"
    ]
    if not texts:
        raise InvalidOutputError(f"no text block in the answer (stop_reason={stop_reason!r})")
    try:
        data = json.loads("".join(texts))
    except json.JSONDecodeError as e:
        raise InvalidOutputError(f"answer is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise InvalidOutputError("answer is valid JSON but not an object")
    return data, usage, stop_reason


class LlmGateway:
    """Calls Claude on Bedrock with structured outputs, by alias."""

    def __init__(self, models: dict[str, ModelConfig], client=None):
        self._models = models
        self._client = client

    @classmethod
    def from_config(cls, config_dir: Path, client=None) -> "LlmGateway":
        return cls(load_models(Path(config_dir) / "models.yaml"), client=client)

    def model(self, alias: str) -> ModelConfig:
        try:
            return self._models[alias]
        except KeyError:
            raise ModelConfigError(
                f"unknown model alias {alias!r}; known: {sorted(self._models)}"
            ) from None

    def extract(
        self,
        alias: str,
        *,
        system: str,
        prompt: str,
        schema: dict,
        pdf_bytes: bytes | None = None,
    ) -> LlmResult:
        """Ask the model for data matching `schema`. Raises LlmError subclasses on failure."""
        model = self.model(alias)
        body = build_request(model, system=system, prompt=prompt, schema=schema,
                             pdf_bytes=pdf_bytes)
        client = self._client or aws.llm_runtime()

        started = time.monotonic()
        response = client.invoke_model(
            modelId=model.inference_profile_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        payload = json.loads(response["body"].read())
        try:
            data, usage, stop_reason = parse_response(payload)
        except LlmError as e:
            e.model_id = model.model_id
            e.usage = read_usage(payload)
            raise

        # Metadata only: no document content in logs.
        logger.info(
            "LLM call ok: alias=%s profile=%s input_tokens=%s output_tokens=%s latency_ms=%s",
            alias, model.inference_profile_id, usage.input_tokens, usage.output_tokens,
            latency_ms,
        )
        return LlmResult(
            data=data,
            model_alias=alias,
            model_id=model.model_id,
            inference_profile_id=model.inference_profile_id,
            usage=usage,
            stop_reason=stop_reason,
            latency_ms=latency_ms,
        )
