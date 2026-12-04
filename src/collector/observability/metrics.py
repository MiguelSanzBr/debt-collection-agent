from collections.abc import Iterable

from prometheus_client import Counter, Histogram

from collector.domain.models import UsageRow

# labels are bounded enums only (phase, action, model spec): never ids or text
TURNS = Counter("collector_turns_total", "Turnos por fase e ação", ["phase", "action"])
LATENCY = Histogram(
    "collector_turn_latency_seconds", "Latência do turno",
    buckets=(0.5, 1, 2, 3, 5, 8, 12, 20, 30),
)  # fmt: skip
TOKENS = Counter("collector_llm_tokens_total", "Tokens de LLM", ["model", "direction"])
COST = Counter("collector_llm_cost_usd_total", "Custo de LLM em US$", ["model"])
OUTCOMES = Counter("collector_conversation_outcomes_total", "Conversas encerradas", ["outcome"])
HANDOFFS = Counter("collector_handoffs_total", "Transferências para atendente")
VOICE_LATENCY = Histogram(
    "collector_voice_latency_seconds", "Latência do Voicebox por etapa", ["stage"],
    buckets=(0.25, 0.5, 1, 2, 3, 5, 8, 12),
)  # fmt: skip
GUARDRAIL_BLOCKS = Counter("collector_guardrail_blocks_total", "Respostas barradas pelo guardrail")


def record_usage(rows: Iterable[UsageRow]) -> None:
    for r in rows:
        TOKENS.labels(r.model_spec, "in").inc(r.input_tokens)
        TOKENS.labels(r.model_spec, "out").inc(r.output_tokens)
        COST.labels(r.model_spec).inc(r.cost_micro_usd / 1_000_000)
