import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.interpreter import InterpretError, interpret
from collector.domain.phases import Phase
from collector.domain.signals import Intent, Signals
from collector.settings import Settings

PROMPTS = Path(__file__).parents[2] / "prompts"


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def _model(replies: list[dict], seen: list[str] | None = None) -> FunctionModel:
    calls = iter(replies)

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen is not None:
            seen.append(json.dumps([str(m) for m in messages], ensure_ascii=False))
        args = next(calls)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(fn)


async def test_interpreter_returns_signals(settings):
    seen: list[str] = []
    model = _model([{"intent": "accept", "confirmation_quote": "sim, aceito"}], seen)
    r = await interpret(
        "sim, aceito",
        Phase.AWAITING_CONFIRMATION,
        "proposta aberta",
        settings,
        prompt_root=PROMPTS,
        model=model,
    )
    assert r.signals.intent == Intent.ACCEPT
    assert r.signals.confirmation_quote == "sim, aceito"
    assert not r.escalated
    assert r.attempts == [settings.model_interpreter]
    assert r.model_spec == settings.model_interpreter
    assert r.messages
    assert "proposta aberta" in seen[0] and "awaiting_confirmation" in seen[0]


async def test_interpreter_escalates_on_invalid_output(settings):
    model = _model([{"intent": "nonsense"}, {"intent": "nonsense"}, {"intent": "reject"}])
    r = await interpret("não", Phase.NEGOTIATION, "", settings, prompt_root=PROMPTS, model=model)
    assert r.signals.intent == Intent.REJECT
    assert r.escalated
    assert r.model_spec == settings.model_interpreter_strong
    assert "forte" in r.note and "saída inválida" in r.note
    assert r.attempts == [settings.model_interpreter, settings.model_interpreter_strong]
    assert len([m for m in r.messages if isinstance(m, ModelResponse)]) == 3


async def test_interpreter_escalates_on_other_intent(settings):
    model = _model([{"intent": "other"}, {"intent": "price_objection"}])
    r = await interpret(
        "tá caro", Phase.NEGOTIATION, "", settings, prompt_root=PROMPTS, model=model
    )
    assert r.signals.intent == Intent.PRICE_OBJECTION
    assert r.escalated and "other" in r.note
    assert r.attempts == [settings.model_interpreter, settings.model_interpreter_strong]
    assert len([m for m in r.messages if isinstance(m, ModelResponse)]) == 2


async def test_interpreter_other_in_terminal_phase_does_not_escalate(settings):
    r = await interpret(
        "ok", Phase.CLOSED, "", settings, prompt_root=PROMPTS, model=_model([{"intent": "other"}])
    )
    assert r.signals.intent == Intent.OTHER
    assert not r.escalated


async def test_interpreter_strong_failure_keeps_cost_data(settings):
    model = _model([{"intent": "x"}] * 4)
    with pytest.raises(InterpretError) as err:
        await interpret("oi", Phase.NEGOTIATION, "", settings, prompt_root=PROMPTS, model=model)
    assert err.value.attempts == [settings.model_interpreter, settings.model_interpreter_strong]
    assert len([m for m in err.value.messages if isinstance(m, ModelResponse)]) == 4


async def test_empty_strings_from_the_model_mean_not_said(settings):
    # gpt-oss-20b answers "deixe vazio" with "": that is "not said", not an invalid value
    blank = {
        "intent": "prefer_installments",
        "down_payment": "800",
        "vulnerability": "",
        "monthly_amount": "",
        "installments": "",
        "option_number": " ",
        "confirmation_quote": "",
        "birth_date": "",
    }
    model = _model([blank])
    r = await interpret(
        "tenho 800, parcelo o resto", Phase.NEGOTIATION, "", settings,
        prompt_root=PROMPTS, model=model,
    )  # fmt: skip
    assert not r.escalated and r.signals.down_payment == 800
    assert r.signals.vulnerability is None and r.signals.monthly_amount is None
    assert r.signals.installments is None and r.signals.option_number is None
    assert r.signals.confirmation_quote is None and r.signals.birth_date is None


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("R$ 1.000", 1000),  # failed validation: the turn went to a human
        ("1.000", 1000),  # read as 1.000, that is R$ 1,00
        ("1.200,50", Decimal("1200.50")),
        ("R$ 800,00", 800),
        ("150.00", 150),
        ("1.000.000", 1000000),
        (800, 800),
    ],
)
def test_amounts_are_read_the_brazilian_way(raw, value):
    signals = Signals(intent=Intent.PREFER_INSTALLMENTS, down_payment=raw, monthly_amount=raw)
    assert signals.down_payment == value and signals.monthly_amount == value


@pytest.mark.parametrize("raw", ["3", "3x", "3 parcelas", " 3 vezes", 3])
def test_installments_count_tolerates_units(raw):
    assert Signals(intent=Intent.PREFER_INSTALLMENTS, installments=raw).installments == 3
