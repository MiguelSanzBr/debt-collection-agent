"""Modo demonstração: um FunctionModel sem rede que cobre o roteiro do devedor d1."""

import json
import re
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.replies import template_reply
from collector.domain.engine import Action, Decision

DATE = r"\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2}"
# first match wins, so the specific rules come before "sim"
RULES: list[tuple[str, str]] = [
    ("opt_out", r"não me procure|nao me procure|\bpare\b"),
    ("human", r"\bhumano\b|\batendente\b"),
    ("accept", r"op[cç][aã]o\s*\d+"),
    ("monthly_amount", r"(\d[\d.]*(?:,\d{1,2})?)\s*(?:reais\s*)?(?:por|ao|/)\s*m[eê]s"),
    ("prefer_installments", r"(\d+)\s*(?:vezes|x)\b"),
    ("prefer_cash", r"à vista|a vista"),
    ("price_objection", r"\bcaro\b|não tenho|nao tenho"),
    ("accept", r"\b(?:sim|pode fechar|confirmo|fechado)\b"),
]


def _signals(text: str) -> dict[str, Any]:
    low = text.lower()
    for intent, pattern in RULES[:2]:  # an exit request wins over any other content
        if re.search(pattern, low):
            return {"intent": intent}
    d = None if re.search(r"r\$|reais", low) else re.search(DATE, text)
    if d and (c := re.search(r"(?<!\d)\d{3}(?!\d)", text.replace(d[0], ""))):
        return {"intent": "provide_identity", "birth_date": d[0], "cpf_prefix": c[0]}
    for intent, pattern in RULES[2:]:
        if m := re.search(pattern, low):
            clause = re.split(r"[.;!?]", low[: m.start()])[-1]
            if intent != "price_objection" and re.search(r"\bn[ãa]o\b", clause):
                return {"intent": "reject"}  # "não confirmo", "não quero à vista"
            extra: dict[str, Any] = {}
            if intent == "accept" and (n := re.search(r"\d+", m[0])):
                extra = {"option_number": int(n[0])}
            elif intent == "accept":
                extra = {"confirmation_quote": m[0]}
            elif intent == "monthly_amount":  # "1.200,50" -> "1200.50"
                extra = {"monthly_amount": m[1].replace(".", "").replace(",", ".")}
            elif intent == "prefer_installments":
                extra = {"installments": int(m[1])}
            return {"intent": intent, **extra}
    return {"intent": "other"}


def _respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))
    payload = json.loads(str(prompt.content))
    if info.output_tools:  # the interpreter asks for structured Signals
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, _signals(payload["message"]))]
        )
    decision = Decision(Action(payload["action"]), (), None, "", {}, payload["facts"])
    return ModelResponse(parts=[TextPart(template_reply(decision, {}))])


def demo_model() -> FunctionModel:
    return FunctionModel(_respond)
