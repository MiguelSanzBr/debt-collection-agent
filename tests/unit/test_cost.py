import json
from pathlib import Path

from structlog.testing import capture_logs

from collector.observability.cost import cost_micro_usd

FIXTURES = Path(__file__).parents[1] / "fixtures" / "usage"


def _load(vendor: str) -> dict:
    return json.loads((FIXTURES / f"{vendor}.json").read_text())


def test_anthropic_cost_counts_cache_once() -> None:
    fx = _load("anthropic")
    # usage real do spike (opus, 2ª chamada, cache lido): input_tokens já inclui o cache.
    # fresh = 10000 - 9985 = 15 -> 15 * 4,00 = 60
    # cache lido = 9985 * 0,20 = 1997; saída = 4 * 20,00 = 80; escrita = 0
    # total = 60 + 1997 + 80 = 2137 micro-US$ (= US$ 0,002137, igual ao custo do pydantic-ai)
    assert cost_micro_usd(fx["model"], fx["usage"]) == 2137
    assert fx["expected_micro_usd"] == 2137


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
