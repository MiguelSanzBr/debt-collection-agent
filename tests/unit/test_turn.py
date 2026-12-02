import asyncio
import json
import shutil
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import structlog
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.interpreter import InterpretError
from collector.domain.models import UsageRow
from collector.domain.phases import Phase
from collector.domain.policy import load_policy
from collector.infra.seed import seed
from collector.settings import Settings
from collector.turn import REDACTED, SAFE_REPLY, TurnResult, TurnService
from tests.fakes import FakePayment, FixedClock, InMemoryStore

ROOT = Path(__file__).parents[2]
P = load_policy(ROOT / "policies" / "retail" / "0001.yaml")
PROMPTS = ROOT / "prompts"
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # terça 12:00 em São Paulo
TARGETS = {
    "runtime": {
        "turn_timeout_s": 5,
        "max_cost_usd_per_conversation": 0.50,
        "max_turns_per_conversation": 30,
        "history_budget_tokens": 6000,
    }
}
IDENTITY = {"intent": "provide_identity", "birth_date": "12/03/1985", "cpf_prefix": "012"}


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    # these tests drive the interpreter → engine → writer flow; the agent: test_negotiator.py
    return Settings(_env_file=None, negotiation_mode="pipeline")


def interpreter(
    *scripted: dict,
    delay: float = 0.0,
    inflight: list[int] | None = None,
    seen: list[str] | None = None,
):
    calls = iter(scripted)

    async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen is not None:
            seen.append(
                next(p for p in messages[-1].parts if isinstance(p, UserPromptPart)).content
            )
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


async def make(settings, models, store=None, targets=TARGETS, payment=None, prompts=PROMPTS):
    store = store or InMemoryStore()
    await seed(store, NOW.date())

    @asynccontextmanager
    async def factory():
        yield store

    service = TurnService(
        factory, FixedClock(NOW), payment or FakePayment(), P, settings, targets, prompts,
        models=models,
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


async def test_open_refuses_a_second_active_conversation(settings):
    service, store = await make(settings, {})
    first = await opened(service)
    assert await service.open("d1") == ["conversation_already_open"]
    assert len(store.conversations) == 1
    store.conversations[first].phase = Phase.CLOSED
    assert isinstance(await service.open("d1"), TurnResult)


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
        fixed = r.decision["action"] == "propose"  # the proposal summary is fixed text (R18)
        assert {u.component for u in rows} == {"interpreter"} | (set() if fixed else {"writer"})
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


async def test_closed_conversation_gets_fixed_reply_without_llm_and_keeps_the_message(settings):
    service, store = await make(settings, {"interpreter": FunctionModel(boom)})
    cid = await opened(service)
    store.conversations[cid].phase = Phase.CLOSED
    store.conversations[cid].presented_options = ("any",)  # identity was verified
    r = await service.handle(cid, "não me liguem mais")
    assert "encerrada" in r.reply and r.phase == Phase.CLOSED
    assert store.conversations[cid].turn == 0 and not store.usage and not store.decisions
    last = store.messages[-1]
    assert (last.role, last.content, last.trace_id) == ("debtor", "não me liguem mais", r.trace_id)
    (event,) = await store.list_events(trace_id=r.trace_id)
    assert (event.kind, event.payload) == ("message_after_close", {"phase": "closed"})


async def test_post_close_message_is_redacted_when_identity_was_never_verified(settings):
    wrong = {**IDENTITY, "birth_date": "01/01/2000"}
    models = {"interpreter": interpreter(wrong, wrong, wrong), "writer": writer()}
    service, store = await make(settings, models)
    cid = await opened(service)
    for _ in range(3):
        await service.handle(cid, "nasci 01/01/2000")
    assert store.conversations[cid].phase == Phase.CLOSED
    r = await service.handle(cid, "nasci 12/03/1985, CPF 012.345.678-90")
    assert store.messages[-1].content == REDACTED
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert kinds == ["message_after_close"]


async def test_post_close_message_is_kept_raw_when_identity_was_verified(settings):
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
    for t in ["12/03/1985 e 012", "quero à vista", "sim", "sim, pode fechar"]:
        await service.handle(cid, t)
    assert store.conversations[cid].phase == Phase.AGREEMENT_CLOSED
    await service.handle(cid, "obrigado, valeu")
    assert store.messages[-1].content == "obrigado, valeu"


async def test_decision_failure_is_logged_with_ids(settings, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("boom")

    monkeypatch.setattr("collector.turn.decide", broken)
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, store = await make(settings, models)
    cid = await opened(service)
    with structlog.testing.capture_logs() as logs:
        r = await service.handle(cid, "12/03/1985 e 012")
    (entry,) = [e for e in logs if e["event"] == "decision_failed"]
    assert (entry["conversation_id"], entry["trace_id"]) == (cid, r.trace_id)
    assert entry["log_level"] == "error"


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


async def test_writer_failure_uses_template_and_records_cost(settings):
    def empty(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("   ")])

    models = {"interpreter": interpreter(IDENTITY), "writer": FunctionModel(empty)}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert "Loja Exemplo" in r.reply and r.decision["action"] == "present_offer"
    rows = await store.list_usage(trace_id=r.trace_id)
    assert {u.component for u in rows} == {"interpreter", "writer"}


async def test_writer_provider_error_uses_template(settings):
    models = {"interpreter": interpreter(IDENTITY), "writer": FunctionModel(boom)}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert "Loja Exemplo" in r.reply


async def test_escalation_timeout_keeps_first_call_cost(settings):
    n = [0]

    async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        n[0] += 1
        if n[0] > 2:  # escalated run
            await asyncio.sleep(5)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"intent": "x"})])

    targets = {"runtime": TARGETS["runtime"] | {"turn_timeout_s": 0.2}}
    models = {"interpreter": FunctionModel(fn), "writer": FunctionModel(boom)}
    service, store = await make(settings, models, targets=targets)
    cid = await opened(service)
    r = await service.handle(cid, "oi")
    assert r.phase == Phase.HUMAN_HANDOFF and r.decision["rule_ids"] == ["R25"]
    rows = await store.list_usage(trace_id=r.trace_id)
    assert len(rows) == 2 and {u.component for u in rows} == {"interpreter"}


async def test_interpreter_provider_error_hands_off_and_records_nothing_extra(settings):
    models = {"interpreter": FunctionModel(boom), "writer": FunctionModel(boom)}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "oi")
    assert r.decision["rule_ids"] == ["R25"] and r.phase == Phase.HUMAN_HANDOFF


async def test_interpret_error_without_attempts_does_not_crash(settings, monkeypatch):
    async def fail(*args, **kwargs):
        raise InterpretError("sem tentativas", [], [])

    monkeypatch.setattr("collector.turn.interpret", fail)
    service, store = await make(settings, {})
    cid = await opened(service)
    r = await service.handle(cid, "oi")
    assert r.decision["rule_ids"] == ["R25"]


async def test_interpreter_context_has_options_proposal_and_offer_flags(settings):
    seen: list[str] = []
    models = {
        "interpreter": interpreter(
            IDENTITY,
            {"intent": "prefer_cash"},
            {"intent": "accept", "confirmation_quote": "sim"},
            {"intent": "ask_info"},
            seen=seen,
        ),
        "writer": writer(),
    }
    service, store = await make(settings, models)
    cid = await opened(service)
    for text in ["12/03/1985 e 012", "quero à vista", "sim"]:
        await service.handle(cid, text)
    assert "Opção 1:" in seen[1] and "proposta aberta" not in seen[1]
    assert seen[1].index("Opção 1:") < seen[1].index("Opção 2:")
    assert "offer_human" not in seen[2]
    last = store.decisions[-1]
    flags = {"offer_human": "sim", "offer_callback": "sim"}
    store.decisions[-1] = replace(last, facts=last.facts | flags)
    await service.handle(cid, "e agora?")
    for expected in ("Opção 1:", "proposta aberta", "offer_human: sim", "offer_callback: sim"):
        assert expected in seen[3]


async def test_identification_messages_are_stored_redacted(settings):
    models = {
        "interpreter": interpreter(IDENTITY, {"intent": "prefer_cash"}, seen=(seen := [])),
        "writer": writer(),
    }
    service, store = await make(settings, models)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 e 012")
    await service.handle(cid, "quero à vista")
    debtor_msgs = [m.content for m in store.messages if m.role == "debtor"]
    assert debtor_msgs == ["[dados de identificação omitidos]", "quero à vista"]
    assert "12/03/1985" in seen[0]  # the interpreter still sees the raw text


async def test_template_fallback_is_guarded(settings, monkeypatch):
    models = {"interpreter": interpreter(IDENTITY), "writer": FunctionModel(boom)}
    service, store = await make(settings, models)
    monkeypatch.setattr("collector.turn.template_reply", lambda *a: "Pague R$ 9,99")
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert r.reply == SAFE_REPLY
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert "guardrail_blocked" in kinds


async def test_template_error_sends_safe_reply(settings, monkeypatch):
    def broken(*a):
        raise KeyError("fato ausente")

    models = {"interpreter": interpreter(IDENTITY), "writer": FunctionModel(boom)}
    service, store = await make(settings, models)
    monkeypatch.setattr("collector.turn.template_reply", broken)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert r.reply == SAFE_REPLY
    assert store.messages[-1].content == SAFE_REPLY


async def test_guardrail_replaces_invented_amount_with_template(settings):
    models = {"interpreter": interpreter(IDENTITY), "writer": writer("Pague só R$ 1,23 hoje")}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
    assert "1,23" not in r.reply and "Loja Exemplo" in r.reply
    assert all("1,23" not in m.content for m in store.messages)
    blocked = [
        e for e in await store.list_events(trace_id=r.trace_id) if e.kind == "guardrail_blocked"
    ]
    assert blocked and blocked[0].payload["violations"] == [
        "amount_without_source:123",
        "missing_required:option",  # and it quoted none of the offered amounts,
        "missing_required:creditor",  # nor the creditor and the debt values (R11)
        "missing_required:debt",
    ]


async def test_rollback_on_unexpected_error(settings):
    store = ExplodingUsageStore()
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, store = await make(settings, models, store=store)
    cid = await opened(service)
    with pytest.raises(RuntimeError, match="disco cheio"):
        await service.handle(cid, "12/03/1985 e 012")
    assert store.conversations[cid].turn == 0
    assert len(store.messages) == 1 and not store.decisions


async def test_writer_omitting_total_and_pix_falls_back_to_template(settings):
    models = {
        "interpreter": interpreter(
            IDENTITY,
            {"intent": "prefer_cash"},
            {"intent": "accept", "confirmation_quote": "sim"},
            {"intent": "accept", "confirmation_quote": "sim, pode fechar"},
        ),
        "writer": writer("vou conferir e te aviso"),
    }
    service, store = await make(settings, models)
    cid = await opened(service)
    results = [
        await service.handle(cid, t)
        for t in ["12/03/1985 e 012", "quero à vista", "sim", "sim, pode fechar"]
    ]
    propose, confirm = results[2], results[3]
    assert [propose.decision["action"], confirm.decision["action"]] == ["propose", "confirm"]
    assert "Total: R$" in propose.reply and "conferir" not in propose.reply
    assert "PIX-" in confirm.reply and "conferir" not in confirm.reply
    blocked = {
        r.decision["action"]: [
            e.payload["violations"]
            for e in await store.list_events(trace_id=r.trace_id)
            if e.kind == "guardrail_blocked"
        ]
        for r in (propose, confirm)
    }
    # the proposal is fixed text (no writer to block); the confirmation still goes through it
    assert blocked == {"propose": [], "confirm": [["missing_required:pix_code"]]}


CASH_DEAL = (
    IDENTITY,
    {"intent": "prefer_cash"},
    {"intent": "accept", "confirmation_quote": "sim"},
    {"intent": "accept", "confirmation_quote": "sim, pode fechar"},
)


async def test_confirm_on_a_debt_closed_elsewhere_hands_off_and_keeps_the_turn(settings):
    service, store = await make(
        settings, {"interpreter": interpreter(*CASH_DEAL), "writer": writer()}
    )
    cid = await opened(service)
    for text in ["12/03/1985 e 012", "quero à vista", "sim"]:
        await service.handle(cid, text)
    debt = store.debts["d1-1"]
    store.debts["d1-1"] = replace(debt, status="in_agreement")  # agreement in another conversation
    store.debts["d1-2"] = replace(debt, id="d1-2")  # a newer open debt keeps the quotes non-empty
    await store.commit()
    r = await service.handle(cid, "sim, pode fechar")
    assert r.phase == Phase.HUMAN_HANDOFF and r.decision["rule_ids"] == ["R25"]
    assert not store.agreements and store.debts["d1-2"].status == "open"
    assert [p.status for p in store.proposals.values()] == ["rejected"]
    assert [m.content for m in store.messages[-2:]] == ["sim, pode fechar", r.reply]
    assert {u.component for u in await store.list_usage(trace_id=r.trace_id)} == {"interpreter"}
    assert store.conversations[cid].turn == 4


async def test_offer_accepted_after_midnight_is_recalculated(settings):
    accept = {"intent": "accept", "installments": 6}
    models = {"interpreter": interpreter(IDENTITY, accept), "writer": writer()}
    service, store = await make(settings, models)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 e 012")
    yesterday = store.conversations[cid].presented_options
    service.clock.advance(days=1)
    r = await service.handle(cid, "quero o de 6 vezes")
    assert r.decision["action"] == "present_options" and r.phase == Phase.NEGOTIATION
    fresh = store.conversations[cid].presented_options
    assert fresh and fresh != yesterday


async def test_llm_prompts_and_ledger_use_the_service_prompt_root(settings, tmp_path):
    root = tmp_path / "prompts"
    shutil.copytree(PROMPTS, root)
    header = "---\nversion: 9999\nprevious: '0001'\ncreated_at: 2026-12-01\nreason: teste\n---\n"
    for name in ("interpreter", "writer"):
        (root / name / "9999_teste.md").write_text(f"{header}MARCADOR-{name}\n")
    seen: list[str | None] = []

    def interp(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info.instructions)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, IDENTITY)])

    def write(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info.instructions)
        return ModelResponse(parts=[TextPart("ok")])

    models = {"interpreter": FunctionModel(interp), "writer": FunctionModel(write)}
    service, store = await make(settings, models, prompts=root)
    r = await service.handle(await opened(service), "12/03/1985 e 012")
    assert seen == ["MARCADOR-interpreter", "MARCADOR-writer"]
    ids = {u.prompt_id for u in await store.list_usage(trace_id=r.trace_id)}
    assert ids == {"interpreter@9999", "writer@9999"}


async def test_missing_history_budget_still_calls_writer(settings):
    runtime = {k: v for k, v in TARGETS["runtime"].items() if k != "history_budget_tokens"}
    calls: list[int] = []

    def counting(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append(1)
        return writer().function(messages, info)  # type: ignore[misc]

    models = {"interpreter": interpreter(IDENTITY), "writer": FunctionModel(counting)}
    service, _ = await make(settings, models, targets={"runtime": runtime})
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 012")
    assert calls


async def test_prompt_ids_are_resolved_once_per_turn(settings, monkeypatch):
    service, _ = await make(settings, {"interpreter": interpreter(IDENTITY), "writer": writer()})
    cid = await opened(service)
    calls: list[int] = []
    real = service._ids
    monkeypatch.setattr(service, "_ids", lambda: calls.append(1) or real())
    await service.handle(cid, "12/03/1985 012")
    assert len(calls) == 1


async def test_identity_turns_use_the_fixed_text_without_the_writer(settings):
    # the identity request has a fixed format (R6/R7), like the opening: no LLM writes it
    partial = {"intent": "provide_identity", "cpf_prefix": "012"}
    models = {"interpreter": interpreter(partial), "writer": writer(invent="Informe tudo de novo.")}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "meus dígitos são 012")
    assert r.decision["action"] == "ask_identity"
    assert r.reply.startswith("Ainda não consegui confirmar: falta a data de nascimento")
    rows = await store.list_usage(trace_id=r.trace_id)
    assert [u.component for u in rows] == ["interpreter"]
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert "guardrail_blocked" not in kinds


async def test_proposal_is_the_fixed_summary_with_a_clear_yes(settings):
    # a weak writer dropped the first due date and the "reply yes" question from the summary
    models = {
        "interpreter": interpreter(IDENTITY, {"intent": "prefer_cash"}, {"intent": "accept"}),
        "writer": writer(invent="Opção 1: total R$ 1.038,00."),
    }
    service, store = await make(settings, models)
    cid = await opened(service)
    for text in ("12/03/1985 e 012", "quero à vista"):
        await service.handle(cid, text)
    r = await service.handle(cid, "pode ser")
    assert r.decision["action"] == "propose"
    assert r.reply.startswith("Perfeito! Confira o resumo do acordo:\nValor original:")
    assert r.reply.endswith("responda “sim” que eu confirmo.")
