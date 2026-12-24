"""Cost per document, from the usage of each paid service and src/config/pricing.yaml.

Counted: the Claude call on Bedrock (tokens), Textract (pages) and the Lambda run
(GB-seconds and the request). Not counted: S3, DynamoDB, SQS and CloudWatch, each
well under 1% of the cost of a document at this volume. Prices are list prices
in USD (free tiers not subtracted), converted to EUR with the fixed exchange rate
in the same file, so the same usage always gives the same cost.
"""

from dataclasses import dataclass
from pathlib import Path

import yaml

from engine.llm_gateway import Usage

# Bedrock cache writes are billed at the 5-minute price: the engine does not ask
# for the 1-hour cache.
MODEL_PRICE_KEYS = ("input", "output", "cache_read", "cache_write_5m")


class PricingError(ValueError):
    """src/config/pricing.yaml is missing a price or has an invalid value."""


@dataclass(frozen=True)
class ModelPrices:
    standard: dict[str, float]  # USD per unit_tokens
    long_context: dict[str, float] | None = None
    long_context_threshold_tokens: int | None = None


@dataclass(frozen=True)
class Pricing:
    unit_tokens: int
    models: dict[str, ModelPrices]
    model_price_date: str
    textract_per_page: float
    textract_price_date: str
    lambda_gb_second: float
    lambda_request: float
    lambda_price_date: str
    lambda_architecture: str
    usd_per_eur: float
    exchange_rate_date: str

    def check_model(self, model_id: str) -> None:
        """Fail now, not on every document, when a model has no price."""
        if model_id not in self.models:
            raise PricingError(f"no price for model {model_id!r} in pricing.yaml")


@dataclass(frozen=True)
class DocumentCost:
    cost_eur: float
    usage: dict  # stored as JSON text in the record's "usage" column


def load_pricing(path: Path) -> Pricing:
    """Read and check src/config/pricing.yaml."""
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        raise PricingError(f"{path} must contain a mapping")
    try:
        textract = raw["textract"]
        lambda_ = raw["lambda"]
        rate = raw["exchange_rate"]
        return Pricing(
            unit_tokens=_positive(raw["unit_tokens"], "unit_tokens"),
            models={mid: _model_prices(mid, p) for mid, p in raw["models"].items()},
            model_price_date=str(raw["price_list_publication_date"]),
            textract_per_page=_positive(
                textract["detect_document_text_per_page"], "textract price"
            ),
            textract_price_date=str(textract["price_list_publication_date"]),
            lambda_gb_second=_positive(lambda_["gb_second"], "lambda gb_second"),
            lambda_request=_positive(lambda_["request"], "lambda request"),
            lambda_price_date=str(lambda_["price_list_publication_date"]),
            lambda_architecture=_architecture(lambda_["architecture"]),
            usd_per_eur=_positive(rate["usd_per_eur"], "usd_per_eur"),
            exchange_rate_date=str(rate["date"]),
        )
    except (KeyError, TypeError, AttributeError) as e:
        raise PricingError(f"{path}: missing or invalid entry {e}") from None


def _positive(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise PricingError(f"{what} must be a positive number, got {value!r}")
    return value


def _architecture(value) -> str:
    if value not in ("x86_64", "arm64"):
        raise PricingError(f"lambda architecture must be x86_64 or arm64, got {value!r}")
    return value


def _model_prices(model_id: str, entry: dict) -> ModelPrices:
    def table(name: str) -> dict[str, float]:
        prices = entry[name]
        return {k: _positive(prices[k], f"{model_id} {name} {k}") for k in MODEL_PRICE_KEYS}

    if "long_context" not in entry:
        return ModelPrices(standard=table("standard"))
    threshold = entry["long_context_threshold_tokens"]
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold <= 0:
        raise PricingError(f"{model_id}: long_context_threshold_tokens must be a positive integer")
    return ModelPrices(table("standard"), table("long_context"), threshold)


def model_cost_usd(pricing: Pricing, model_id: str, usage: Usage) -> float:
    """Cost of one Claude call. A prompt (input + cache reads + cache writes) above
    the model's long-context threshold pays the long-context prices for all tokens."""
    prices = pricing.models[model_id]
    prompt_tokens = (
        usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    )
    table = prices.standard
    if prices.long_context and prompt_tokens > prices.long_context_threshold_tokens:
        table = prices.long_context
    total = (
        usage.input_tokens * table["input"]
        + usage.output_tokens * table["output"]
        + usage.cache_read_input_tokens * table["cache_read"]
        + usage.cache_creation_input_tokens * table["cache_write_5m"]
    )
    return total / pricing.unit_tokens


def lambda_cost_usd(pricing: Pricing, duration_ms: int, memory_mb: int) -> float:
    """Compute (GB-seconds) plus the request. No memory known: 0."""
    if not memory_mb:
        return 0.0
    gb_seconds = (memory_mb / 1024) * (duration_ms / 1000)
    return gb_seconds * pricing.lambda_gb_second + pricing.lambda_request


def document_cost(
    pricing: Pricing,
    *,
    model_id: str | None,
    usage: Usage | None,
    textract_pages: int,
    lambda_ms: int,
    lambda_memory_mb: int,
) -> DocumentCost:
    """Cost of one document. model_id and usage are None when no model answer came
    back (for example a Bedrock error): the model cost is then 0."""
    usage = usage or Usage()
    model_usd = model_cost_usd(pricing, model_id, usage) if model_id else 0.0
    textract_usd = textract_pages * pricing.textract_per_page
    lambda_usd = lambda_cost_usd(pricing, lambda_ms, lambda_memory_mb)
    total_usd = model_usd + textract_usd + lambda_usd
    return DocumentCost(
        cost_eur=round(total_usd / pricing.usd_per_eur, 8),
        usage={
            "model_id": model_id,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_input_tokens": usage.cache_read_input_tokens,
            "cache_creation_input_tokens": usage.cache_creation_input_tokens,
            "textract_pages": textract_pages,
            "lambda_ms": lambda_ms,
            "lambda_memory_mb": lambda_memory_mb,
            "cost_usd": {
                "model": round(model_usd, 8),
                "textract": round(textract_usd, 8),
                "lambda": round(lambda_usd, 8),
                "total": round(total_usd, 8),
            },
            "usd_per_eur": pricing.usd_per_eur,
            "exchange_rate_date": pricing.exchange_rate_date,
            "price_dates": {
                "model": pricing.model_price_date,
                "textract": pricing.textract_price_date,
                "lambda": pricing.lambda_price_date,
            },
        },
    )
