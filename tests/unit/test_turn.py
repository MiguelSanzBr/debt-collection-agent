import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.domain.models import UsageRow
from collector.domain.phases import Phase
from collector.domain.policy import load_policy
from collector.infra.seed import seed
from collector.settings import Settings
from collector.turn import TurnResult, TurnService
from tests.fakes import FakePayment, FixedClock, InMemoryStore

ROOT = Path(__file__).parents[2]
P = load_policy(ROOT / "policies" / "retail" / "0001.yaml")
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # terça 12:00 em São Paulo
TARGETS = {
    "runtime": {
        "max_rounds": 5,
        "turn_timeout_s": 5,
        "max_cost_usd_per_conversation": 0.50,
        "max_turns_per_conversation": 30,
    }
}
IDENTITY = {"intent": "provide_identity", "birth_date": "12/03/1985", "cpf_prefix": "012"}


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def interpreter(*scripted: dict, delay: float = 0.0, inflight: list[int] | None = None):
    calls = iter(scripted)

    async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if inflight is not None:
            inflight.append(inflight[-1] + 1)
        await asyncio.sleep(delay)
        args = next(calls)
        if inflight is not None:
            inflight.append(inflight[-1] - 1)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(fn)


def writer(invent: str | None = None):
    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))  # type: ignore[union-attr]
        facts = json.loads(str(prompt.content))["facts"]
        return ModelResponse(parts=[TextPart(invent or " ".join(facts.values()) or "ok")])

    return FunctionModel(fn)


def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    raise RuntimeError("provedor fora do ar")


class ExplodingUsageStore(InMemoryStore):
    async def add_usage(self, usage: UsageRow) -> None:
        raise RuntimeError("disco cheio")


async def make(settings, models, store=None, targets=TARGETS, payment=None):
    store = store or InMemoryStore()
    await seed(store, NOW.date())

    @asynccontextmanager
    async def factory():
        yield store

    service = TurnService(
        factory, FixedClock(NOW), payment or FakePayment(), P, settings, targets,
        ROOT / "prompts", models=models,
    )  # fmt: skip
    return service, store


async def opened(service) -> str:
    result = await service.open("d1")
    assert isinstance(result, TurnResult)
    return result.conversation_id


async def test_open_creates_conversation_with_template(settings):
    service, store = await make(settings, {})
    result = await service.open("d1")
    assert isinstance(result, TurnResult)
    assert result.phase == Phase.IDENTIFICATION
    assert "Ana" in result.reply and result.decision["action"] == "OPEN"
    assert result.decision["rule_ids"] == ["R5", "R6"]
    conv = store.conversations[result.conversation_id]
    assert conv.phase == Phase.IDENTIFICATION and conv.turn == 0
    assert [m.role for m in store.messages] == ["agent"]
    assert [e.kind for e in store.events] == ["phase_changed"]


async def test_open_blocked_returns_reasons(settings):
    service, store = await make(settings, {})
    assert await service.open("d9") == ["no_eligible_debt"]
    assert await service.open("nobody") == ["debtor_not_found"]
    assert not store.conversations


async def test_open_blocked_when_verification_locked(settings):
    service, store = await make(settings, {})
    debtor = store.debtors["d1"]
    debtor.locked_until = datetime(2026, 12, 2, tzinfo=UTC)
    assert await service.open("d1") == ["verification_locked"]


async def test_happy_path_cash_agreement(settings):
    models = {
        "interpreter": interpreter(
            IDENTITY,
            {"intent": "prefer_cash"},
            {"intent": "accept", "confirmation_quote": "sim"},
            {"intent": "accept", "confirmation_quote": "sim, pode fechar"},
        ),
        "writer": writer(),
    }
    service, store = await make(settings, models)
    cid = await opened(service)
    texts = ["12/03/1985 e 012", "quero à vista", "sim", "sim, pode fechar"]
    results = [await service.handle(cid, t) for t in texts]
    assert [r.decision["action"] for r in results] == [
        "present_offer", "present_options", "propose", "confirm",
    ]  # fmt: skip
    last = results[-1]
    assert last.phase == Phase.AGREEMENT_CLOSED
    assert "PIX-" in last.reply  # fatos do motor + pix da execução chegam ao redator
    assert len(store.agreements) == 1
    decisions = await store.list_decisions(cid)
    assert [d.turn for d in decisions] == [1, 2, 3, 4]
    usage = await store.list_usage(conversation_id=cid)
    assert {u.component for u in usage} == {"interpreter", "writer"}
    for r in results:
        rows = await store.list_usage(trace_id=r.trace_id)
        assert {u.component for u in rows} == {"interpreter", "writer"}
        assert all(u.policy_version == P.version for u in rows)
    events = await store.list_events(trace_id=last.trace_id)
    assert {"phase_changed", "decision", "turn_completed"} <= {e.kind for e in events}
    done = next(e for e in events if e.kind == "turn_completed")
    assert isinstance(done.payload["latency_ms"], int)
    assert len(await store.list_messages(cid)) == 1 + 2 * 4


async def test_one_decision_row_and_ledger_rows_per_turn(settings):
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert len(await store.list_decisions(trace_id=r.trace_id)) == 1
    rows = await store.list_usage(trace_id=r.trace_id)
    assert sorted(u.component for u in rows) == ["interpreter", "writer"]
    assert store.conversations[cid].turn == 1


async def test_closed_conversation_gets_fixed_reply_without_llm(settings):
    service, store = await make(settings, {"interpreter": FunctionModel(boom)})
    cid = await opened(service)
    conv = store.conversations[cid]
    conv.phase = Phase.AGREEMENT_CLOSED
    before = len(store.messages)
    r = await service.handle(cid, "oi?")
    assert "encerrada" in r.reply and r.phase == Phase.AGREEMENT_CLOSED
    assert store.conversations[cid].turn == 0 and len(store.messages) == before


async def test_unknown_conversation_raises(settings):
    service, _ = await make(settings, {})
    with pytest.raises(KeyError):
        await service.handle("nope", "oi")


async def test_concurrent_messages_are_serialized(settings):
    inflight = [0]
    models = {
        "interpreter": interpreter(IDENTITY, {"intent": "human"}, delay=0.05, inflight=inflight),
        "writer": writer(),
    }
    service, store = await make(settings, models)
    cid = await opened(service)
    a, b = await asyncio.gather(service.handle(cid, "um"), service.handle(cid, "dois"))
    assert max(inflight) == 1
    assert sorted(d.turn for d in await store.list_decisions(cid)) == [1, 2]
    assert {a.phase, b.phase} == {Phase.NEGOTIATION, Phase.HUMAN_HANDOFF}


async def test_r25_timeout_hands_off(settings):
    targets = {"runtime": TARGETS["runtime"] | {"turn_timeout_s": 0.05}}
    models = {"interpreter": interpreter(IDENTITY, delay=1), "writer": FunctionModel(boom)}
    service, store = await make(settings, models, targets=targets)
    cid = await opened(service)
    r = await service.handle(cid, "oi")
    assert r.phase == Phase.HUMAN_HANDOFF
    assert r.decision["action"] == "handoff" and r.decision["rule_ids"] == ["R25"]
    assert "atendente" in r.reply


async def test_r25_cost_cap_hands_off(settings):
    service, store = await make(settings, {"interpreter": FunctionModel(boom)})
    cid = await opened(service)
    await store.add_usage(
        UsageRow("t", cid, 0, "writer", "x", "p", P.version, 0, 0, 0, 0, 500_000, NOW)
    )
    r = await service.handle(cid, "oi")
    assert r.phase == Phase.HUMAN_HANDOFF and r.decision["rule_ids"] == ["R25"]
    assert "custo" in r.decision["explanation"]


async def test_turn_cap_hands_off(settings):
    targets = {"runtime": TARGETS["runtime"] | {"max_turns_per_conversation": 1}}
    models = {"interpreter": interpreter({"intent": "ask_info"}), "writer": writer()}
    service, store = await make(settings, models, targets=targets)
    cid = await opened(service)
    store.conversations[cid].turn = 1
    r = await service.handle(cid, "oi")
    assert r.phase == Phase.HUMAN_HANDOFF and r.decision["rule_ids"] == ["R25"]
    assert "turnos" in r.decision["explanation"]


async def test_interpreter_failure_hands_off_and_records_cost(settings):
    models = {
        "interpreter": interpreter({"intent": "nonsense"}, {"intent": "nonsense"},
                                   {"intent": "nonsense"}, {"intent": "nonsense"}),
        "writer": FunctionModel(boom),
    }  # fmt: skip
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "oi")
    assert r.phase == Phase.HUMAN_HANDOFF and r.decision["rule_ids"] == ["R25"]
    rows = await store.list_usage(trace_id=r.trace_id)
    assert rows and {u.component for u in rows} == {"interpreter"}
    assert len(await store.list_decisions(trace_id=r.trace_id)) == 1


async def test_writer_failure_uses_template(settings):
    models = {"interpreter": interpreter(IDENTITY), "writer": FunctionModel(boom)}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert "Loja Exemplo" in r.reply and r.decision["action"] == "present_offer"
    assert {u.component for u in await store.list_usage(trace_id=r.trace_id)} == {"interpreter"}


async def test_guardrail_replaces_invented_amount_with_template(settings):
    models = {"interpreter": interpreter(IDENTITY), "writer": writer("Pague só R$ 1,23 hoje")}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert "1,23" not in r.reply and "Loja Exemplo" in r.reply
    blocked = [
        e for e in await store.list_events(trace_id=r.trace_id) if e.kind == "guardrail_blocked"
    ]
    assert blocked and blocked[0].payload["violations"] == ["amount_without_source:123"]


async def test_rollback_on_unexpected_error(settings):
    store = ExplodingUsageStore()
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, store = await make(settings, models, store=store)
    cid = await opened(service)
    with pytest.raises(RuntimeError, match="disco cheio"):
        await service.handle(cid, "12/03/1985 e 012")
    assert store.conversations[cid].turn == 0
    assert len(store.messages) == 1 and not store.decisions
