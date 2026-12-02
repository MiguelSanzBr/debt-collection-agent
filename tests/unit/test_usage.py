from datetime import UTC, datetime

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.usage import RequestUsage
from structlog.testing import capture_logs

from collector.domain.models import Conversation, UsageRow
from collector.domain.phases import Phase
from collector.observability.usage import cost_per_agreement, costs, usage_rows
from tests.fakes import InMemoryStore

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
OPUS = "anthropic:claude-opus-5-5"
HAIKU = "anthropic:claude-haiku-5-5"


def response(model_name: str, i: int, o: int, read: int = 0, write: int = 0) -> ModelResponse:
    usage = RequestUsage(
        input_tokens=i, output_tokens=o, cache_read_tokens=read, cache_write_tokens=write
    )
    return ModelResponse(parts=[TextPart("ok")], usage=usage, model_name=model_name)


def rows(messages: list[ModelMessage], spec: str = OPUS, specs: list[str] | None = None):
    return usage_rows(
        messages, trace_id="t1", conversation_id="c1", turn=2, component="writer",
        model_spec=spec, prompt_id="writer@1", policy_version="0001", now=NOW, model_specs=specs,
    )  # fmt: skip


def test_one_row_per_model_response() -> None:
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("oi")]),
        response("claude-opus-5-5", 10000, 4, read=9985),
        ModelRequest(parts=[UserPromptPart("de novo")]),
        response("claude-opus-5-5", 100, 10),
    ]
    got = rows(messages)
    assert [(r.input_tokens, r.output_tokens, r.cache_read_tokens) for r in got] == [
        (10000, 4, 9985),
        (100, 10, 0),
    ]
    assert got[0] == UsageRow(
        "t1", "c1", 2, "writer", OPUS, "writer@1", "0001", 10000, 4, 9985, 0, 2137, NOW
    )
    assert got[1].cost_micro_usd == 100 * 4 + 10 * 20


def test_unmapped_model_name_warns_and_falls_back() -> None:
    with capture_logs() as logs:
        got = rows([response("modelo-desconhecido", 1, 1)], specs=[HAIKU, OPUS])
    assert got[0].model_spec == OPUS
    assert logs[0]["event"] == "usage_model_unmapped"


def test_escalated_run_attributes_rows_by_model_name() -> None:
    messages: list[ModelMessage] = [
        response("claude-haiku-5-5", 1000, 10),
        response("claude-opus-5-5", 1000, 10),
        response("modelo-desconhecido", 1000, 10),
    ]
    got = rows(messages, spec=OPUS, specs=[HAIKU, OPUS])
    assert [r.model_spec for r in got] == [HAIKU, OPUS, OPUS]
    assert got[0].cost_micro_usd == 105


async def _store() -> InMemoryStore:
    store = InMemoryStore()
    for cid, outcome in [("c1", "confirm"), ("c2", "confirm"),
                         ("c3", "no_deal"), ("c4", None)]:  # fmt: skip
        phase = Phase.CLOSED if outcome else Phase.NEGOTIATION
        await store.save_conversation(
            Conversation(cid, "d1", phase, 1, 0, 0, 1, (), False, outcome, NOW, None)
        )
    for cid, spec, prompt, i, o, cost in [
        ("c1", OPUS, "writer@1", 100, 10, 1000),
        ("c1", HAIKU, "interpreter@1", 50, 5, 200),
        ("c2", OPUS, "writer@2", 200, 20, 3000),
        ("c3", OPUS, "writer@1", 10, 1, 500),
        ("c4", HAIKU, "interpreter@1", 1, 1, 7),
    ]:
        await store.add_usage(
            UsageRow("t", cid, 1, "x", spec, prompt, "0001", i, o, 0, 0, cost, NOW)
        )
    return store


async def test_costs_group_by_prompt() -> None:
    got = await costs(await _store(), "prompt")
    by_key = {g["key"]: g for g in got}
    assert by_key["writer@1"] == {
        "key": "writer@1", "calls": 2, "input_tokens": 110, "output_tokens": 11,
        "cost_usd": "0.001500",
    }  # fmt: skip
    assert by_key["interpreter@1"]["cost_usd"] == "0.000207"


async def test_costs_group_by_model_and_conversation() -> None:
    store = await _store()
    assert [g["key"] for g in await costs(store, "model")] == [HAIKU, OPUS]
    assert {g["key"]: g["calls"] for g in await costs(store, "model")} == {OPUS: 3, HAIKU: 2}
    assert {g["key"]: g["cost_usd"] for g in await costs(store, "conversation")}["c1"] == "0.001200"


async def test_costs_group_by_outcome_groups_open_conversations() -> None:
    got = {g["key"]: g["cost_usd"] for g in await costs(await _store(), "outcome")}
    assert got == {"confirm": "0.004200", "no_deal": "0.000500", "open": "0.000007"}


async def test_cost_per_agreement() -> None:
    assert await cost_per_agreement(await _store()) == "0.002100"


async def test_cost_per_agreement_counts_agreements_without_usage_rows() -> None:
    store = await _store()
    await store.save_conversation(
        Conversation("c9", "d1", Phase.CLOSED, 1, 0, 0, 1, (), False, "confirm", NOW, NOW)
    )
    assert await cost_per_agreement(store) == "0.001400"  # 4200 / 3
    assert await cost_per_agreement(InMemoryStore()) == "0.000000"


def test_demo_mode_does_not_warn_about_unmapped_models() -> None:
    with capture_logs() as logs:
        got = rows([response("function:_respond:", 0, 0)], spec="demo", specs=["demo", "demo"])
    assert got[0].model_spec == "demo" and logs == []
