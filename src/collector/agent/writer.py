import json
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from collector.domain.engine import Decision
from collector.domain.models import Message
from collector.llm import route
from collector.prompts import load_prompt
from collector.settings import Settings

# default when targets.yaml has no runtime.history_budget_tokens (the value lives there)
HISTORY_BUDGET_TOKENS = 6000


def history(messages: list[Message], budget_tokens: int) -> list[Message]:
    """Drops the oldest whole turns until the estimate fits; the latest turn always stays."""
    turns = [list(g) for _, g in groupby(messages, key=lambda m: m.turn)]
    # shortcut: estimativa chars/4, trocar por count_tokens se o corte errar
    while len(turns) > 1 and sum(len(m.content) for t in turns for m in t) / 4 > budget_tokens:
        turns.pop(0)
    return [m for t in turns for m in t]


@dataclass
class WriteResult:
    text: str
    model_spec: str
    messages: list[ModelMessage]


async def write_reply(
    decision: Decision,
    extra_facts: dict[str, str],
    past: list[Message],
    debtor_message: str,
    settings: Settings,
    *,
    prompt_root: Path,
    model: Model | None = None,
    sink: list[ModelMessage] | None = None,
    history_budget_tokens: int,
) -> WriteResult:
    r = route("writer", settings)
    prompt = load_prompt("writer", prompt_root, settings.prompt_writer_version)
    agent = Agent(
        model or r.model,
        instructions=prompt.text,
        model_settings=r.settings,
        retries=3 if r.spec.startswith("local:") else 1,
    )
    trimmed = history(past, history_budget_tokens)
    content = json.dumps(
        {
            "action": decision.action.value,
            "facts": decision.facts | extra_facts,
            "debtor_message": debtor_message,
            "history": [{"role": m.role, "content": m.content} for m in trimmed],
        },
        ensure_ascii=False,
    )
    with capture_run_messages() as captured:
        try:
            result = await agent.run(content)
        finally:  # failed or cancelled runs still cost tokens
            if sink is not None:
                sink.extend(captured)
    if not result.output.strip():
        raise ValueError("redator devolveu texto vazio")
    return WriteResult(result.output, r.spec, result.new_messages())
