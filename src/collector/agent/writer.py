import json
from dataclasses import dataclass
from pathlib import Path

from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from collector.domain.engine import Decision
from collector.domain.models import Message
from collector.llm import route
from collector.prompts import load_prompt
from collector.settings import Settings

PROMPTS = Path(__file__).parents[3] / "prompts"
HISTORY_TURNS = 6


@dataclass
class WriteResult:
    text: str
    model_spec: str
    messages: list[ModelMessage]


async def write_reply(
    decision: Decision,
    extra_facts: dict[str, str],
    history: list[Message],
    debtor_message: str,
    settings: Settings,
    *,
    model: Model | None = None,
    sink: list[ModelMessage] | None = None,
) -> WriteResult:
    r = route("writer", settings)
    prompt = load_prompt("writer", PROMPTS, settings.prompt_writer_version)
    agent = Agent(
        model or r.model,
        instructions=prompt.text,
        model_settings=r.settings,
        retries=3 if r.spec.startswith("local:") else 1,
    )
    content = json.dumps(
        {
            "action": decision.action.value,
            "facts": decision.facts | extra_facts,
            "debtor_message": debtor_message,
            "history": [{"role": m.role, "content": m.content} for m in history[-HISTORY_TURNS:]],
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
