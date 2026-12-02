"""The negotiation agent: the assistant converses and calls tools; the engine decides each one."""

import json

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.domain.phases import Phase
from collector.settings import Settings
from collector.turn import SAFE_REPLY, TurnResult
from tests.unit.test_turn import IDENTITY, interpreter, make, opened, writer


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)  # negotiation_mode defaults to "agent"


def _tool_returns(messages: list[ModelMessage]) -> list[dict]:
    return [
        p.content
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]


def agent(*steps):
    """Scripted assistant. Each step is a list of (tool, args) calls, or a function that gets
    the tool results so far and returns the final text."""
    script = iter(steps)

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        step = next(script)
        if callable(step):
            return ModelResponse(parts=[TextPart(step(_tool_returns(messages)))])
        return ModelResponse(parts=[ToolCallPart(name, json.dumps(args)) for name, args in step])

    return FunctionModel(fn)


def first_option(returns: list[dict]) -> str:
    facts = returns[-1]["fatos"]
    return next(v for k, v in facts.items() if k.startswith("option:"))


async def identified(settings, negotiator):
    models = {"interpreter": interpreter(IDENTITY), "writer": writer(), "negotiator": negotiator}
    service, store = await make(settings, models)
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")  # identification stays deterministic
    assert r.decision["action"] == "present_offer" and r.phase == Phase.NEGOTIATION
    return service, store, cid


async def test_tools_go_through_the_engine_and_the_reply_is_the_assistants(settings):
    negotiator = agent(
        [("ver_opcoes", {"entrada": "680"})],
        lambda rs: f"Dá sim! Com essa entrada fica assim: {first_option(rs)}. Posso preparar?",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "tenho 680, posso parcelar o resto?")
    assert isinstance(r, TurnResult) and r.decision["action"] == "present_options"
    assert r.reply.startswith("Dá sim! Com essa entrada fica assim: entrada de R$ 680,00")
    decisions = await store.list_decisions(cid)
    assert decisions[-1].facts["debtor_down_payment"] == "R$ 680,00"
    assert decisions[-1].interpreter_model == settings.model_writer  # the negotiator's model
    rows = await store.list_usage(trace_id=r.trace_id)
    assert {u.component for u in rows} == {"negotiator"}


async def test_invented_amount_falls_back_to_the_engine_text(settings):
    negotiator = agent([("ver_opcoes", {"forma": "a_vista"})], lambda rs: "Faço por R$ 1,23 hoje.")
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "quero à vista")
    assert "1,23" not in r.reply and r.reply.startswith("Você pode pagar à vista por R$")
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert "guardrail_blocked" in kinds


async def test_small_talk_needs_no_tool_and_records_no_decision(settings):
    negotiator = agent(lambda rs: "Entendo, desculpe a confusão! Me conta o que cabe para você?")
    service, store, cid = await identified(settings, negotiator)
    before = len(await store.list_decisions(cid))
    r = await service.handle(cid, "você não me entende?")
    assert r.reply == "Entendo, desculpe a confusão! Me conta o que cabe para você?"
    assert r.decision["action"] == "converse" and r.phase == Phase.NEGOTIATION
    assert len(await store.list_decisions(cid)) == before


async def test_counteroffer_outside_the_policy_is_saved_and_promised_a_reply(settings):
    negotiator = agent(
        [("salvar_contraproposta", {"resumo": "só em 60 vezes", "parcelas": "60"})],
        lambda rs: "Registrei sua proposta e em breve você recebe um retorno!",
        lambda rs: "unused",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "só consigo em 60 vezes, nada além disso")
    assert (r.decision["action"], r.decision["rule_ids"]) == ("counteroffer", ["R28"])
    assert r.phase == Phase.HUMAN_HANDOFF and "retorno" in r.reply
    saved = (await store.list_decisions(cid))[-1].facts
    assert saved["counteroffer_installments"] == "60"
    assert saved["counteroffer"] == "só em 60 vezes"
    after = await service.handle(cid, "e aí, alguma resposta?")  # no LLM after the handoff
    assert after.reply.startswith("Sua conversa está com a nossa equipe, e em breve você recebe")


async def test_choosing_an_option_proposes_with_the_fixed_summary(settings):
    negotiator = agent(
        [("escolher_opcao", {"numero": 1})], lambda rs: "Fechado, te mando o resumo."
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "quero a primeira")
    assert r.decision["action"] == "propose" and r.phase == Phase.AWAITING_CONFIRMATION
    assert r.reply.startswith("Perfeito! Confira o resumo do acordo:\nValor original:")


async def test_confirming_needs_the_debtors_own_yes(settings):
    negotiator = agent(
        [("escolher_opcao", {"numero": 1})],
        lambda rs: "resumo",
        [("confirmar_acordo", {"trecho": "sim"})],  # the debtor said "talvez"
        lambda rs: "Só para confirmar: posso fechar?",
    )
    service, store, cid = await identified(settings, negotiator)
    await service.handle(cid, "quero a primeira")
    r = await service.handle(cid, "talvez")
    assert r.decision["action"] == "clarify" and r.phase == Phase.AWAITING_CONFIRMATION
    assert not store.agreements


async def test_provider_failure_before_any_tool_hands_off_r25(settings):
    def boom(messages, info):
        raise RuntimeError("provedor fora do ar")

    service, store, cid = await identified(settings, FunctionModel(boom))
    r = await service.handle(cid, "e aí?")
    assert r.decision["rule_ids"] == ["R25"] and r.phase == Phase.HUMAN_HANDOFF
    assert r.reply != SAFE_REPLY


async def test_tools_after_the_conversation_closed_are_refused(settings):
    negotiator = agent(
        [("falar_com_atendente", {}), ("ver_opcoes", {"forma": "a_vista"})],
        lambda rs: "Tudo bem, vou te passar para uma pessoa da equipe.",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "quero falar com alguém")
    assert r.decision["action"] == "handoff" and r.phase == Phase.HUMAN_HANDOFF
    actions = [d.action for d in await store.list_decisions(cid)]
    assert actions[-1] == "handoff" and "present_options" not in actions[-1:]


async def test_pipeline_mode_keeps_the_interpreter_and_writer(settings):
    pipeline = settings.model_copy(update={"negotiation_mode": "pipeline"})
    models = {
        "interpreter": interpreter(IDENTITY, {"intent": "prefer_cash"}),
        "writer": writer(),
    }
    service, store = await make(pipeline, models)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 e 012")
    r = await service.handle(cid, "quero à vista")
    assert r.decision["action"] == "present_options"
    rows = await store.list_usage(trace_id=r.trace_id)
    assert {u.component for u in rows} == {"interpreter", "writer"}
