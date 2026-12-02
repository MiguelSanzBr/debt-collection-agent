import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError
from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from collector.domain.phases import TERMINAL, Phase
from collector.domain.signals import Intent, Signals
from collector.llm import Route, route
from collector.prompts import load_prompt
from collector.settings import Settings


class InterpretError(UnexpectedModelBehavior):
    def __init__(self, message: str, messages: list[ModelMessage], attempts: list[str]):
        super().__init__(message)
        self.messages = messages
        self.attempts = attempts


@dataclass
class InterpretResult:
    signals: Signals
    model_spec: str
    escalated: bool
    note: str
    messages: list[ModelMessage]
    attempts: list[str]


async def _run(
    r: Route,
    content: str,
    settings: Settings,
    prompt_root: Path,
    model: Model | None,
    sink: list[ModelMessage] | None,
) -> tuple[Signals | None, list[ModelMessage]]:
    prompt = load_prompt("interpreter", prompt_root, settings.prompt_interpreter_version)
    agent = Agent(
        model or r.model,
        output_type=Signals,
        instructions=prompt.text,
        model_settings=r.settings,
        retries=3 if r.spec.startswith("local:") else 1,
    )
    with capture_run_messages() as captured:
        try:
            result = await agent.run(content)
        except (UnexpectedModelBehavior, ValidationError):
            return None, list(captured)  # failed runs still cost tokens
        finally:  # also on cancellation (timeout): the caller bills what was captured
            if sink is not None:
                sink.extend(captured)
    return result.output, result.new_messages()


async def interpret(
    message: str,
    phase: Phase,
    context: str,
    settings: Settings,
    *,
    prompt_root: Path,
    model: Model | None = None,
    sink: list[ModelMessage] | None = None,
) -> InterpretResult:
    content = json.dumps(
        {"phase": phase.value, "context": context, "message": message}, ensure_ascii=False
    )
    first = route("interpreter", settings)
    signals, messages = await _run(first, content, settings, prompt_root, model, sink)
    if signals is not None and (signals.intent != Intent.OTHER or phase in TERMINAL):
        return InterpretResult(signals, first.spec, False, first.note, messages, [first.spec])
    reason = "saída inválida" if signals is None else "intenção other com fase aberta"
    strong = route("interpreter", settings, escalate=True)
    signals, more = await _run(strong, content, settings, prompt_root, model, sink)
    if signals is None:
        raise InterpretError(
            "intérprete forte devolveu saída inválida",
            messages + more,
            [first.spec, strong.spec],
        )
    note = f"{strong.note} ({reason})"
    return InterpretResult(
        signals, strong.spec, True, note, messages + more, [first.spec, strong.spec]
    )
