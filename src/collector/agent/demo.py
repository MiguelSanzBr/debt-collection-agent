"""Modo demonstração: um FunctionModel sem rede que cobre o roteiro do devedor d1."""

import json
import re
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.agent.replies import template_reply
from collector.domain.engine import MONTHS, Action, Decision

NOT_IDENTITY = r"r\$|reais|(?:por|ao|/)\s*m[eê]s|vezes|\d\s*x\b|op[cç][aã]o|parcela"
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


def _identity(text: str) -> dict[str, Any] | None:
    """Reads the identity the way a sloppy debtor types it; the engine judges what is complete."""
    low = text.lower()
    if re.search(NOT_IDENTITY, low):
        return None
    iso = re.search(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", low)
    full_cpf = re.search(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)", low)
    rest = low
    for found in (iso, full_cpf):
        rest = rest.replace(found[0], " ") if found else rest
    cpf = full_cpf[0] if full_cpf else None
    compact = year = None
    day_month: list[str] = []
    for token in re.findall(r"\d+|[^\W\d_]+", rest):  # "12 03 e 1985", "12 de março de 85"
        if token in MONTHS and len(day_month) == 1:
            day_month.append(f"{MONTHS[token]:02d}")
        elif not token.isdigit():
            continue
        elif len(token) == 8 and not compact:
            compact = token  # 12031985
        elif len(token) == 4 and token[:2] in ("19", "20") and not year:
            year = token
        elif len(token) <= 2 and len(day_month) < 2:
            day_month.append(token)
        elif len(token) <= 2 and len(day_month) == 2 and not year:
            year = token  # "12/3/85"
        elif len(token) >= 3 and not cpf:
            cpf = token  # "012", "0123"
    parts = [*day_month, year] if year else day_month
    birth = iso[0] if iso else compact or "/".join(p for p in parts if p) or None
    if not (birth or cpf):
        return None
    return {"intent": "provide_identity", "birth_date": birth, "cpf_prefix": cpf}


def _plan(low: str) -> dict[str, Any]:
    """Numbers of a payment plan: "800 de entrada", "o resto em 6x", "100 por mês"."""
    plan: dict[str, Any] = {}
    for m in re.finditer(r"\d[\d.]*(?:,\d{1,2})?", low):
        after, value = low[m.end() :], m[0].replace(".", "").replace(",", ".")
        if re.match(r"\s*(?:x\b|vezes)", after):
            plan.setdefault("installments", int(float(value)))
        elif re.match(r"\s*(?:reais\s*)?(?:por|ao|/)\s*m[eê]s", after):
            plan.setdefault("monthly_amount", value)
        else:
            plan.setdefault("down_payment", value)
    return plan


def _signals(text: str, phase: str | None = None) -> dict[str, Any]:
    low = text.lower()
    for intent, pattern in RULES[:2]:  # an exit request wins over any other content
        if re.search(pattern, low):
            return {"intent": intent}
    if phase == "identification" and (identity := _identity(text)):
        return identity
    if "entrada" in low and not re.search(r"\bn[ãa]o\b", low):  # beats "à vista" in the sentence
        return {"intent": "prefer_installments", **_plan(low)}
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
            parts=[
                ToolCallPart(
                    info.output_tools[0].name, _signals(payload["message"], payload["phase"])
                )
            ]
        )
    decision = Decision(Action(payload["action"]), (), None, "", {}, payload["facts"])
    return ModelResponse(parts=[TextPart(template_reply(decision, {}))])


def demo_model() -> FunctionModel:
    return FunctionModel(_respond)
