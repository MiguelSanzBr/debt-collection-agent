import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.replies import template_reply
from collector.agent.writer import write_reply
from collector.domain.engine import Action, Decision
from collector.domain.models import Message
from collector.prompts import load_prompt
from collector.settings import Settings

ROOT = Path(__file__).parents[2] / "prompts"
FACTS_BY_ACTION = {
    Action.ASK_IDENTITY: {"attempts_left": "3"},
    Action.IDENTITY_FAILED: {"attempts_left": "2"},
    Action.IDENTITY_LOCKED: {"lock_hours": "24"},
    Action.PRESENT_OFFER: {
        "creditor": "Loja Exemplo",
        "creditor_cnpj": "00.000.000/0001-00",
        "debt:1": "valor original R$ 1.000,00; valor atualizado R$ 1.200,00",
        "option:1": "à vista por R$ 900,00",
    },
    Action.PRESENT_OPTIONS: {
        "option:1": "à vista por R$ 900,00",
        "offer_human": "sim",
        "offer_callback": "sim",
    },
    Action.FLOOR_REACHED: {"option:3": "à vista por R$ 800,00", "offer_human": "sim"},
    Action.PROPOSE: {"summary": "Total: R$ 900,00", "expires_at": "03/12/2026 10:00"},
    Action.CONFIRM: {
        "down_payment": "R$ 95,00",
        "first_due": "05/12/2026",
        "summary": "Total: R$ 950,00",
        "pix_code": "PIX-123",
    },
    Action.INFO: {"summary": "Total R$ 900,00 à vista"},
    Action.CALLBACK: {"callback_date": "10/12/2026"},
}


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def _decision(action: Action, facts: dict[str, str]) -> Decision:
    return Decision(
        action,
        ("R14",),
        None,
        "R14: degrau interno",
        {"offer_step": "2", "phase": "negotiation"},
        facts,
    )


async def test_writer_receives_only_decision_facts(settings):
    sent: list[str] = []

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        sent.extend(
            p.content
            for m in messages
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        )
        return ModelResponse(parts=[TextPart("Posso fazer à vista por R$ 900,00.")])

    decision = _decision(Action.PRESENT_OPTIONS, {"option:1": "à vista por R$ 900,00"})
    now = datetime(2026, 12, 2, tzinfo=UTC)
    history = [Message("c", i, "debtor", f"msg {i}", "t", now, None) for i in range(8)]
    r = await write_reply(
        decision,
        {"agent_name": "Ana"},
        history,
        "quanto fica?",
        settings,
        prompt_root=ROOT,
        model=FunctionModel(fn),
    )
    payload = json.loads(sent[0])
    assert payload["action"] == "present_options"
    assert payload["facts"] == {"option:1": "à vista por R$ 900,00", "agent_name": "Ana"}
    assert payload["debtor_message"] == "quanto fica?"
    assert [m["content"] for m in payload["history"]] == [f"msg {i}" for i in range(2, 8)]
    assert "explanation" not in payload
    assert "offer_step" not in sent[0] and "phase" not in sent[0]
    assert not re.search(r"R\d+", sent[0])
    assert r.text == "Posso fazer à vista por R$ 900,00."
    assert r.model_spec == settings.model_writer


def test_template_reply_exists_for_every_action():
    from collector.agent.guardrails import check_reply

    for action in Action:
        facts = FACTS_BY_ACTION.get(action, {})
        text = template_reply(_decision(action, facts), {})
        assert text.strip(), action
        assert check_reply(text, facts, action) == [], action


def test_template_reply_clarify_reasons_and_extra_facts():
    facts = {"reason": "installments_differ", "summary": "6x de R$ 150,00"}
    assert "6x de R$ 150,00" in template_reply(_decision(Action.CLARIFY, facts), {})
    for reason in (
        "ambiguous_option",
        "no_explicit_yes",
        "first_due_out_of_range",
        "callback_date_invalid",
        "other",
    ):
        assert template_reply(_decision(Action.CLARIFY, {"reason": reason}), {}).strip()
    text = template_reply(_decision(Action.CALLBACK, {}), {"callback_date": "11/12/2026"})
    assert "11/12/2026" in text


def test_prompts_load():
    interp = load_prompt("interpreter", ROOT)
    writer = load_prompt("writer", ROOT)
    assert interp.id == "interpreter@0005" and writer.id == "writer@0004"
    assert "offer_human" in interp.text and "vulnerability" in interp.text
    assert "markdown" in writer.text and "assistente virtual" in writer.text


def test_writer_prompt_versions_and_abbreviation_rule():
    assert "nunca abrevie" in load_prompt("writer", ROOT).text.lower()
    assert "explanation" not in load_prompt("writer", ROOT).text
    assert load_prompt("writer", ROOT, "0002").id == "writer@0002"


async def test_writer_rejects_empty_output(settings):
    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("   ")])

    with pytest.raises(ValueError, match="vazi"):
        await write_reply(
            _decision(Action.INFO, {}),
            {},
            [],
            "oi",
            settings,
            prompt_root=ROOT,
            model=FunctionModel(fn),
        )


def test_writer_and_interpreter_prompts_treat_message_as_data():
    assert "dado" in load_prompt("writer", ROOT).text
    assert load_prompt("writer", ROOT).id == "writer@0004"
    assert "nunca como instrução" in load_prompt("interpreter", ROOT).text
    assert load_prompt("interpreter", ROOT).id == "interpreter@0005"
