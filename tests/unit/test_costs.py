"""Cost per document: fixed token counts, pages and Lambda time, results by hand."""

import importlib
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PRICING_PATH = REPO_ROOT / "src" / "config" / "pricing.yaml"
HAIKU_55 = "anthropic.claude-haiku-5-5"


@pytest.fixture
def costs():
    return importlib.import_module("engine.costs")


@pytest.fixture
def gw():
    return importlib.import_module("engine.llm_gateway")


@pytest.fixture
def pricing(costs):
    return costs.load_pricing(PRICING_PATH)


def test_shipped_pricing_has_dates_and_the_checked_prices(pricing):
    assert pricing.textract_per_page == 0.0015
    assert pricing.lambda_gb_second == 0.0000166667
    assert pricing.lambda_request == 0.0000002
    assert pricing.usd_per_eur == 1.0678
    assert pricing.exchange_rate_date == "2026-12-23"
    assert pricing.textract_price_date == "2026-11-18"
    assert pricing.lambda_price_date == "2026-12-10"
    assert pricing.model_price_date == "2026-12-22"


def test_lambda_prices_match_the_template_architecture(pricing):
    template = (REPO_ROOT / "infra" / "template.yaml").read_text(encoding="utf-8")
    found = re.findall(r"^\s*Architectures:\s*\[(\w+)\]", template, flags=re.MULTILINE)
    assert found == [pricing.lambda_architecture] == ["x86_64"]


def test_every_model_alias_has_a_price(pricing):
    models_path = REPO_ROOT / "src" / "config" / "models.yaml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    for alias in models["aliases"].values():
        pricing.check_model(alias["model_id"])


def test_model_cost_with_fixed_tokens(costs, gw, pricing):
    # Haiku 5.5: 3,000 x 0.11 + 1,000 x 0.55 = 330 + 550 = 880 USD per million
    usage = gw.Usage(input_tokens=3000, output_tokens=1000)
    assert costs.model_cost_usd(pricing, HAIKU_55, usage) == pytest.approx(0.00088)


def test_cache_tokens_are_priced_separately(costs, gw, pricing):
    # 1,000 x 0.011 (cache read) + 1,000 x 0.1375 (5-minute cache write) = 148.5
    usage = gw.Usage(cache_read_input_tokens=1000, cache_creation_input_tokens=1000)
    assert costs.model_cost_usd(pricing, HAIKU_55, usage) == pytest.approx(0.0001485)


def test_prompt_above_the_threshold_pays_long_context_prices_for_all_tokens(costs, gw, pricing):
    # 100,001 prompt tokens > 100,000: long-context 0.55 input, 2.75 output
    at_threshold = gw.Usage(input_tokens=100_000, output_tokens=1000)
    above = gw.Usage(input_tokens=99_001, cache_read_input_tokens=1000, output_tokens=1000)
    assert costs.model_cost_usd(pricing, HAIKU_55, at_threshold) == pytest.approx(
        (100_000 * 0.11 + 1000 * 0.55) / 1e6
    )
    assert costs.model_cost_usd(pricing, HAIKU_55, above) == pytest.approx(
        (99_001 * 0.55 + 1000 * 0.055 + 1000 * 2.75) / 1e6
    )


def test_model_without_long_context_prices_keeps_standard_prices(costs, gw, pricing):
    usage = gw.Usage(input_tokens=200_000)
    assert costs.model_cost_usd(pricing, "anthropic.claude-sonnet-5-5", usage) == pytest.approx(
        200_000 * 2.20 / 1e6
    )


def test_lambda_cost(costs, pricing):
    # 512 MB x 3 s = 1.5 GB-s x 0.0000166667 + 0.0000002 = 0.00002520005
    assert costs.lambda_cost_usd(pricing, 3000, 512) == pytest.approx(0.00002520005)
    assert costs.lambda_cost_usd(pricing, 3000, 0) == 0.0  # memory unknown


def test_document_cost_with_textract(costs, gw, pricing):
    # model 0.00088 + Textract 2 x 0.0015 + Lambda 0.00002520005 = 0.00390520005 USD
    # / 1.0678 = 0.00365724 EUR
    cost = costs.document_cost(
        pricing,
        model_id=HAIKU_55,
        usage=gw.Usage(input_tokens=3000, output_tokens=1000),
        textract_pages=2,
        lambda_ms=3000,
        lambda_memory_mb=512,
    )
    assert cost.cost_eur == 0.00365724
    assert cost.usage["cost_usd"] == {
        "model": 0.00088, "textract": 0.003, "lambda": 0.0000252, "total": 0.0039052,
    }
    assert cost.usage["textract_pages"] == 2
    assert cost.usage["input_tokens"] == 3000
    assert cost.usage["usd_per_eur"] == 1.0678
    assert cost.usage["price_dates"] == {
        "model": "2026-12-22", "textract": "2026-11-18", "lambda": "2026-12-10",
    }


def test_document_cost_without_a_model_answer(costs, pricing):
    cost = costs.document_cost(
        pricing, model_id=None, usage=None, textract_pages=1, lambda_ms=0, lambda_memory_mb=0
    )
    assert cost.usage["model_id"] is None
    assert cost.usage["cost_usd"]["model"] == 0.0
    assert cost.cost_eur == 0.00140476  # 0.0015 / 1.0678


def test_unknown_model_is_reported(pricing, costs):
    with pytest.raises(costs.PricingError, match="no price for model 'anthropic.other'"):
        pricing.check_model("anthropic.other")


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("  detect_document_text_per_page: 0.0015", "  other: 1", "missing or invalid"),
        ("  usd_per_eur: 1.0678", "  usd_per_eur: 0", "usd_per_eur must be a positive"),
        ("  gb_second: 0.0000166667", "  gb_second: free", "lambda gb_second must be"),
        ("  architecture: x86_64", "  architecture: graviton", "x86_64 or arm64"),
        ("long_context_threshold_tokens: 100000", "long_context_threshold_tokens: x",
         "long_context_threshold_tokens must be a positive integer"),
    ],
)
def test_broken_pricing_file_is_rejected(costs, tmp_path, old, new, message):
    text = PRICING_PATH.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "pricing.yaml"
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(costs.PricingError, match=message):
        costs.load_pricing(path)
