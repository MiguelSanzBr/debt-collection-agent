import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from collector.domain.phases import TERMINAL, Phase
from collector.domain.signals import Intent, Signals
from collector.llm import Route, route
from collector.prompts import load_prompt
from collector.settings import Settings

PROMPTS = Path(__file__).parents[3] / "prompts"


@dataclass
class InterpretResult:
    signals: Signals
    model_spec: str
    escalated: bool
    note: str
    messages: list[ModelMessage]


async def _run(
    r: Route, content: str, settings: Settings, model: Model | None
) -> tuple[Signals, list[ModelMessage]]:
    prompt = load_prompt("interpreter", PROMPTS, settings.prompt_interpreter_version)
    agent = Agent(
        model or r.model,
        output_type=Signals,
        instructions=prompt.text,
        model_settings=r.settings,
        retries=3 if r.spec.startswith("local:") else 1,
    )
    result = await agent.run(content)
    return result.output, result.new_messages()


async def interpret(
    message: str, phase: Phase, context: str, settings: Settings, *, model: Model | None = None
) -> InterpretResult:
    content = json.dumps(
        {"phase": phase.value, "context": context, "message": message}, ensure_ascii=False
    )
    first = route("interpreter", settings)
    reason = ""
    try:
        signals, messages = await _run(first, content, settings, model)
        if signals.intent == Intent.OTHER and phase not in TERMINAL:
            reason = "intenção other com fase aberta"
        else:
            return InterpretResult(signals, first.spec, False, first.note, messages)
    except (UnexpectedModelBehavior, ValidationError):
        reason = "saída inválida"
    strong = route("interpreter", settings, escalate=True)
    signals, messages = await _run(strong, content, settings, model)
    return InterpretResult(signals, strong.spec, True, f"{strong.note} ({reason})", messages)
