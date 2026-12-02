"""The negotiation agent: the assistant converses and calls tools; the engine decides each one."""

import asyncio
import json

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.negotiator import tidy
from collector.domain.phases import Phase
from collector.settings import Settings
from collector.turn import REDACTED, SAFE_REPLY, TurnResult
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
    """Scripted assistant. Each step is a list of (tool, args) calls, a function that gets
    the tool results so far and returns the final text, or a FunctionModel for the request."""
    script = iter(steps)

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        step = next(script)
        if isinstance(step, FunctionModel):
            return step.function(messages, info)  # type: ignore[misc]
        if callable(step):
            return ModelResponse(parts=[TextPart(step(_tool_returns(messages)))])
        return ModelResponse(parts=[ToolCallPart(name, json.dumps(args)) for name, args in step])

    return FunctionModel(fn)


def first_option(returns: list[dict]) -> str:
    facts = returns[-1]["fatos"]
    return next(v for k, v in facts.items() if k.startswith("option:"))


IDENTIFY = {"data_nascimento": "12/03/1985", "cpf_inicio": "012"}


def after_identity(then: FunctionModel) -> FunctionModel:
    """The identity turn (a tool call, then a text the guardrail rejects: the engine's offer),
    then `then`."""
    first = agent([("confirmar_identidade", IDENTIFY)], lambda rs: "Pronto!")
    calls = iter(range(1_000))

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return (first if next(calls) < 2 else then).function(messages, info)  # type: ignore[misc]

    return FunctionModel(fn)


async def identified(settings, negotiator, **models):
    service, store = await make(settings, {"negotiator": after_identity(negotiator), **models})
    cid = await opened(service)
    r = await service.handle(cid, "12/03/1985 e 012")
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


async def test_counteroffer_outside_the_policy_is_saved_and_the_talk_goes_on(settings):
    negotiator = agent(
        [("salvar_contraproposta", {"resumo": "só em 60 vezes", "parcelas": "60"})],
        lambda rs: "Registrei sua proposta e em breve você recebe um retorno!",
        lambda rs: "Claro! Enquanto a equipe analisa, posso te mostrar outras condições?",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "só consigo em 60 vezes, nada além disso")
    assert (r.decision["action"], r.decision["rule_ids"]) == ("counteroffer", ["R28"])
    assert r.phase == Phase.NEGOTIATION and "retorno" in r.reply
    saved = (await store.list_decisions(cid))[-1].facts
    assert saved["counteroffer_installments"] == "60"
    assert saved["counteroffer"] == "só em 60 vezes"
    after = await service.handle(cid, "o que mais você pode fazer?")  # the assistant still talks
    assert after.reply.startswith("Claro! Enquanto a equipe analisa")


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
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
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


def _payload(messages: list[ModelMessage]) -> dict:
    prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))
    return json.loads(str(prompt.content))


async def closed_deal(settings, *after):
    negotiator = agent(
        [("escolher_opcao", {"numero": 1})], lambda rs: "resumo",
        [("confirmar_acordo", {"trecho": "sim"})], lambda rs: "Pronto!",
        *after,
    )  # fmt: skip
    service, store, cid = await identified(settings, negotiator)
    await service.handle(cid, "quero a primeira")
    assert (await service.handle(cid, "sim")).phase == Phase.AGREEMENT_CLOSED
    return service, store, cid


async def test_after_the_agreement_the_assistant_keeps_talking_about_it(settings):
    def about_it(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        payload = _payload(messages)
        deal = payload["contexto"]
        assert payload["fase"] == "agreement_closed" and deal["pix_code"]
        text = f"Foi certo sim! O primeiro vencimento é {deal['first_due']}."
        return ModelResponse(parts=[TextPart(text)])

    service, store, cid = await closed_deal(settings, FunctionModel(about_it))
    r = await service.handle(cid, "foi certo?")
    assert r.reply.startswith("Foi certo sim! O primeiro vencimento é ")
    assert r.phase == Phase.AGREEMENT_CLOSED and r.decision["action"] == "converse"
    assert (store.messages[-1].role, store.messages[-1].content) == ("agent", r.reply)
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert "message_after_close" in kinds  # the team still sees what came after the deal


async def test_after_the_agreement_tools_change_nothing(settings):
    service, store, cid = await closed_deal(
        settings,
        [("ver_opcoes", {"forma": "a_vista"})],
        lambda rs: "Seu acordo segue como combinado." if rs[-1]["encerrada"] else "?",
    )
    before = len(await store.list_decisions(cid))
    r = await service.handle(cid, "e se eu pagar à vista?")
    assert r.reply == "Seu acordo segue como combinado." and r.phase == Phase.AGREEMENT_CLOSED
    assert len(await store.list_decisions(cid)) == before


async def test_after_the_agreement_an_invented_amount_falls_back_to_the_agreement(settings):
    service, store, cid = await closed_deal(settings, lambda rs: "Te dou R$ 1,23 de desconto.")
    r = await service.handle(cid, "tem desconto agora?")
    assert r.reply.startswith("Pronto, acordo confirmado!") and "1,23" not in r.reply
    assert r.phase == Phase.AGREEMENT_CLOSED
    assert not [u for u in store.usage if u.trace_id == r.trace_id and u.component != "negotiator"]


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


# Identification with the assistant: it talks, the engine checks (R6, R7), nothing leaks.
async def opened_with(settings, *steps):
    service, store = await make(settings, {"negotiator": agent(*steps)})
    return service, store, await opened(service)


async def test_a_greeting_gets_a_conversational_identity_request(settings):
    hello = (
        "Oi! Tudo bem, e você? Para sua segurança, me confirma a data de nascimento e os 3 "
        "primeiros dígitos do CPF?"
    )
    service, store, cid = await opened_with(settings, lambda rs: hello)
    r = await service.handle(cid, "oi tudo bem?")
    assert r.reply == hello and r.phase == Phase.IDENTIFICATION
    assert r.decision["action"] == "converse"
    assert store.messages[-2].content == REDACTED  # identification messages stay omitted (R9)


async def test_identity_is_checked_by_the_engine_and_the_offer_comes_in_the_same_turn(settings):
    def offer(rs: list[dict]) -> str:
        f = rs[-1]["fatos"]
        debt = next(v for k, v in f.items() if k.startswith("debt:"))
        return f"Obrigada! Falo em nome de {f['creditor']}: {debt}. Dá para {first_option(rs)}."

    service, store, cid = await opened_with(
        settings, [("confirmar_identidade", {"data_nascimento": "12 de março de 1985",
                                             "cpf_inicio": "012"})], offer,
    )  # fmt: skip
    r = await service.handle(cid, "nasci em 12 de março de 1985, cpf começa com 012")
    assert r.decision["action"] == "present_offer" and r.phase == Phase.NEGOTIATION
    assert r.reply.startswith("Obrigada! Falo em nome de Loja Exemplo")
    (decision,) = await store.list_decisions(cid)
    assert decision.signals["birth_date"] == "***" and decision.signals["cpf_prefix"] == "***"


async def test_no_value_leaks_before_identity(settings):
    service, store, cid = await opened_with(settings, lambda rs: "Sua dívida está em R$ 1.153,33.")
    r = await service.handle(cid, "quanto eu devo?")
    assert "1.153" not in r.reply and r.reply.startswith("Para continuar, preciso confirmar")
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert "guardrail_blocked" in kinds


async def test_wrong_identity_burns_an_attempt_through_the_tool(settings):
    wrong = {"data_nascimento": "12/03/1985", "cpf_inicio": "999"}
    service, store, cid = await opened_with(
        settings, [("confirmar_identidade", wrong)], lambda rs: "Algum dado não confere?"
    )
    r = await service.handle(cid, "12/03/1985 e 999")
    assert r.decision["action"] == "identity_failed" and r.phase == Phase.IDENTIFICATION
    assert store.conversations[cid].verification_attempts == 1


async def test_someone_else_answering_closes_the_conversation(settings):
    service, store, cid = await opened_with(
        settings, [("nao_sou_o_titular", {})], lambda rs: "Tudo bem, obrigada pelo aviso!"
    )
    r = await service.handle(cid, "não sou a Ana, sou a irmã dela")
    assert r.decision["action"] == "close_third_party" and r.phase == Phase.CLOSED


async def test_an_answer_that_skipped_the_engine_is_read_by_the_engine_itself(settings):
    # a weak model answered "500 de entrada e parcelas de 50" with made-up numbers, no tool
    guess = agent(lambda rs: "Claro, fica R$ 1,23 por mês!")
    reads = interpreter({"intent": "prefer_installments", "down_payment": "500"})
    service, store, cid = await identified(settings, guess, interpreter=reads)
    r = await service.handle(cid, "posso pagar 500 e parcelar o resto?")
    assert r.decision["action"] == "present_options" and "1,23" not in r.reply
    assert "entrada de R$ 500,00" in r.reply
    rows = await store.list_usage(trace_id=r.trace_id)
    assert {u.component for u in rows} == {"negotiator", "interpreter"}


async def test_a_claimed_handoff_without_the_tool_is_read_by_the_engine(settings):
    # "já paguei": the model said it registered and forwarded, but called nothing
    guess = agent(lambda rs: "Registramos que você já pagou. Vou encaminhar para a equipe.")
    reads = interpreter({"intent": "already_paid"})
    service, store, cid = await identified(settings, guess, interpreter=reads)
    r = await service.handle(cid, "eu já paguei essa dívida mês passado")
    assert r.decision["action"] == "handoff" and r.phase == Phase.HUMAN_HANDOFF


async def test_a_reply_stuck_in_a_loop_is_replaced(settings):
    loop = agent(lambda rs: "Claro, me conta mais. " + "(fim) (stop) " * 5)
    reads = interpreter({"intent": "other"})
    service, store, cid = await identified(settings, loop, interpreter=reads)
    r = await service.handle(cid, "hmm")
    assert "(stop)" not in r.reply


def test_the_reply_becomes_plain_whatsapp_text():
    raw = "Olá!  \nVocê pode:\n\n\n- pagar à vista;  \n- ou em 6x.\n\nCódigo: `000201PIX`"
    plain = "Você pode:\n\npagar à vista;\nou em 6x.\n\nCódigo: 000201PIX"
    assert tidy(raw, "quanto fica?") == plain
    assert tidy("1. À vista\n2) Em 6x de R$ 1.038,00", "e aí") == "À vista\nEm 6x de R$ 1.038,00"


def test_the_assistant_greets_only_back():
    assert tidy("Olá, consegui confirmar.", "12/03/1985 e 012") == "Consegui confirmar."
    assert tidy("Oi, Ana! Tudo bem? Seguem as condições.", "123") == "Seguem as condições."
    assert tidy("Oi! Tudo bem por aqui.", "oi tudo bem?") == "Oi! Tudo bem por aqui."
    assert tidy("Oito parcelas cabem.", "e 8x?") == "Oito parcelas cabem."
    assert tidy("Oi, consegui melhorar.", "caro") == "Consegui melhorar."


async def test_markdown_bold_is_stripped_from_the_assistants_text(settings):
    negotiator = agent(lambda rs: "Claro! Me conta **quanto** cabe no seu mês?")
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "não sei ainda")
    assert r.reply == "Claro! Me conta quanto cabe no seu mês?"


async def test_a_counteroffer_without_numbers_is_sent_back_for_them(settings):
    negotiator = agent(
        [("salvar_contraproposta", {"resumo": "500 e parcelas de 50"})],  # no numbers: retry
        [("salvar_contraproposta", {"resumo": "500 e parcelas de 50", "entrada": "500",
                                    "valor_mensal": "50"})],
        lambda rs: f"O mais perto que consigo: {first_option(rs)}. Pode ser?",
    )  # fmt: skip
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "posso pagar 500 e parcelar o resto em parcela de 50?")
    assert r.decision["action"] == "present_options" and r.phase == Phase.NEGOTIATION
    assert "entrada de R$ 500,00" in r.reply
    actions = [d.action for d in await store.list_decisions(cid)]
    assert "counteroffer" not in actions  # nothing was saved from the call without numbers


async def test_an_option_counted_from_zero_is_sent_back_to_count_from_one(settings):
    negotiator = agent(
        [("escolher_opcao", {"numero": 0})],  # the context keys end in ":0": retry
        [("escolher_opcao", {"numero": 1})],
        lambda rs: "resumo",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "quero pagar à vista")
    assert r.decision["action"] == "propose" and r.phase == Phase.AWAITING_CONFIRMATION
    actions = [d.action for d in await store.list_decisions(cid)]
    assert "clarify" not in actions  # the call with 0 never reached the engine


async def test_cash_chosen_after_it_left_the_table_is_brought_back_and_proposed(settings):
    negotiator = agent(
        [("ver_opcoes", {"entrada": "680"})],  # the table now holds installment plans only
        lambda rs: f"Com essa entrada: {first_option(rs)}.",
        [("escolher_opcao", {"forma": "a_vista"})],  # "pode ser a de à vista mesmo"
        lambda rs: "resumo",
    )
    service, store, cid = await identified(settings, negotiator)
    await service.handle(cid, "tenho 680 de entrada")
    r = await service.handle(cid, "pode ser a à vista mesmo, consegui o dinheiro")
    assert r.decision["action"] == "propose" and r.phase == Phase.AWAITING_CONFIRMATION
    (proposal,) = [p for p in store.proposals.values() if p.status == "open"]
    assert proposal.option.kind == "cash"
    rules = [(d.action, d.rule_ids) for d in await store.list_decisions(cid)][-2:]
    assert rules == [("present_options", ("R15",)), ("propose", ("R18",))]


# R29: after a handoff the assistant keeps talking and, if the debtor asks, negotiates again.
async def disputed(settings, *after):
    negotiator = agent(
        [("contestar_divida", {"motivo": "não reconheço"})],
        lambda rs: "Entendo, vou passar para a equipe analisar.",
        *after,
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "Não reconheço essa dívida")
    assert r.phase == Phase.HUMAN_HANDOFF
    return service, store, cid


async def _debts(store, cid):
    return await store.list_debts(store.conversations[cid].debtor_id)


async def test_after_a_handoff_the_assistant_answers_and_resumes_on_request(settings):
    def answers(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        payload = _payload(messages)
        on_table = payload["contexto"]
        assert payload["fase"] == "human_handoff" and "contesta" in on_table["situacao"]
        cash = next(k for k in on_table if k.startswith("option:cash:"))
        pct = on_table["desconto:" + cash.removeprefix("option:")]
        text = f"Se quiser pagar, dá {on_table[cash]}, com {pct} de desconto. Quer retomar?"
        return ModelResponse(parts=[TextPart(text)])

    service, store, cid = await disputed(
        settings,
        FunctionModel(answers),
        [("voltar_a_negociar", {"trecho": "quero pagar"})],
        lambda rs: f"Combinado, vamos lá: {first_option(rs)}. Posso preparar?",
    )
    assert {d.status for d in await _debts(store, cid)} == {"disputed"}
    asked = await service.handle(cid, "mas se quiser pagar quanto tenho de desconto?")
    assert asked.phase == Phase.HUMAN_HANDOFF and asked.reply.startswith("Se quiser pagar, dá à")
    r = await service.handle(cid, "quero pagar sim")
    assert r.phase == Phase.NEGOTIATION and r.reply.startswith("Combinado, vamos lá:")
    rules = [(d.action, d.rule_ids) for d in await store.list_decisions(cid)][-2:]
    assert rules == [("resume", ("R29",)), ("info", ("R11",))]
    assert {d.status for d in await _debts(store, cid)} == {"open"}  # the debtor withdrew it
    assert store.conversations[cid].outcome is None


async def test_after_a_handoff_the_assistant_may_say_it_was_forwarded(settings):
    service, store, cid = await disputed(
        settings, lambda rs: "Sua conversa já foi encaminhada para a equipe, que vai analisar."
    )
    r = await service.handle(cid, "e aí?")
    assert r.reply.startswith("Sua conversa já foi encaminhada")


async def test_after_a_handoff_the_debt_is_in_the_context(settings):
    def answers(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        on_table = _payload(messages)["contexto"]
        debt = next(v for k, v in on_table.items() if k.startswith("debt:"))
        return ModelResponse(parts=[TextPart(f"Hoje: {debt}, com a {on_table['creditor']}.")])

    negotiator = agent([("falar_com_atendente", {})], lambda rs: "Certo.", FunctionModel(answers))
    service, store, cid = await identified(settings, negotiator)
    assert (await service.handle(cid, "quero falar com alguém")).phase == Phase.HUMAN_HANDOFF
    r = await service.handle(cid, "ah, quanto tá mesmo?")
    assert r.reply.startswith("Hoje: valor original R$ ")


async def test_a_handoff_is_not_undone_in_the_same_turn(settings):
    negotiator = agent(
        [("falar_com_atendente", {}), ("voltar_a_negociar", {"trecho": "quero"})],
        lambda rs: "Vou te passar para uma pessoa da equipe.",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "quero falar com alguém")
    assert r.phase == Phase.HUMAN_HANDOFF
    assert [d.action for d in await store.list_decisions(cid)][-1] == "handoff"


async def test_tools_called_together_are_decided_one_at_a_time(settings):
    # the model sent two calls in one response; run in parallel, both passed the phase check and
    # the second tried to leave "closed": the turn failed and the opt-out became an R25 handoff
    negotiator = agent([("parar_contato", {}), ("parar_contato", {})], lambda rs: "Tudo bem.")
    service, store, cid = await identified(settings, negotiator)
    real = store.open_proposal

    async def like_a_database(conversation_id):  # a real store yields between check and apply
        await asyncio.sleep(0)
        return await real(conversation_id)

    store.open_proposal = like_a_database
    r = await service.handle(cid, "não me procure mais")
    assert r.phase == Phase.CLOSED and r.decision["action"] == "opt_out"
    assert [d.action for d in await store.list_decisions(cid)][-1] == "opt_out"


async def test_opting_out_still_works_after_a_handoff(settings):
    service, store, cid = await disputed(
        settings, [("parar_contato", {})], lambda rs: "Tudo bem, não vamos mais contatar você."
    )
    r = await service.handle(cid, "não me procure mais")
    assert r.phase == Phase.CLOSED and store.debtors[store.conversations[cid].debtor_id].opted_out


async def test_a_failing_assistant_after_a_handoff_keeps_the_fixed_reply(settings):
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("provedor fora do ar")

    service, store, cid = await disputed(settings, FunctionModel(boom))
    r = await service.handle(cid, "e agora?")  # R25 cannot hand off twice: no crash
    assert r.phase == Phase.HUMAN_HANDOFF and "equipe" in r.reply
    kinds = [e.kind for e in await store.list_events(trace_id=r.trace_id)]
    assert "message_after_close" in kinds  # still kept for the team


async def test_a_yes_without_an_open_proposal_is_sent_back_to_prepare_one(settings):
    negotiator = agent(
        [("confirmar_acordo", {"trecho": "sim"})],  # "sim" to "posso preparar à vista?": retry
        [("escolher_opcao", {"forma": "a_vista"})],
        lambda rs: "resumo",
    )
    service, store, cid = await identified(settings, negotiator)
    r = await service.handle(cid, "sim")
    assert r.decision["action"] == "propose" and r.phase == Phase.AWAITING_CONFIRMATION
    assert "clarify" not in [d.action for d in await store.list_decisions(cid)]
