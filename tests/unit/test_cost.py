import json
from pathlib import Path

from structlog.testing import capture_logs

from collector.observability.cost import cost_micro_usd

FIXTURES = Path(__file__).parents[1] / "fixtures" / "usage"


def _load(vendor: str) -> dict:
    return json.loads((FIXTURES / f"{vendor}.json").read_text())


def test_anthropic_cost_counts_cache_once() -> None:
    fx = _load("anthropic")
    assert cost_micro_usd(fx["model"], fx["usage"]) == fx["expected_micro_usd"]


def test_openai_cost_subtracts_cached() -> None:
    fx = _load("openai")
    assert cost_micro_usd(fx["model"], fx["usage"]) == fx["expected_micro_usd"]


def test_gemini_cost_adds_thinking() -> None:
    fx = _load("google")
    assert cost_micro_usd(fx["model"], fx["usage"]) == fx["expected_micro_usd"]
    without = {**fx["usage"], "thinking_tokens": 0}
    assert cost_micro_usd(fx["model"], without) < fx["expected_micro_usd"]


def test_local_and_demo_cost_zero() -> None:
    usage = {"input_tokens": 1000, "output_tokens": 1000}
    with capture_logs() as logs:
        assert cost_micro_usd("local:gpt-oss-20b", usage) == 0
        assert cost_micro_usd("demo", usage) == 0
    assert logs == []


def test_unknown_model_costs_zero() -> None:
    with capture_logs() as logs:
        assert cost_micro_usd("anthropic:claude-inexistente", {"input_tokens": 5}) == 0
    assert logs[0]["event"] == "llm_price_unknown"
