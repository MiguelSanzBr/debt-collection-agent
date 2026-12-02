import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.interpreter import InterpretError, interpret
from collector.domain.phases import Phase
from collector.domain.signals import Intent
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
