from dataclasses import dataclass
from typing import Literal

from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from collector.agent.demo import demo_model
from collector.settings import Settings


def create_model(spec: str, settings: Settings) -> Model | str:
    vendor, _, model_id = spec.partition(":")
    if vendor == "demo":
        return demo_model()
    if vendor == "anthropic" and settings.anthropic_api_key:
        key = settings.anthropic_api_key.get_secret_value()
        return AnthropicModel(model_id, provider=AnthropicProvider(api_key=key))
    if vendor != "local":
        return spec
    provider = OpenAIProvider(base_url=settings.local_llm_base_url, api_key="lm-studio")
    return OpenAIChatModel(model_id, provider=provider)


def model_settings(spec: str, effort: str) -> ModelSettings:
    if spec.startswith("anthropic:"):
        extra_body: dict[str, object] = {"fallbacks": "default"}  # server retries on a substitute
        if effort:
            extra_body["output_config"] = {"effort": effort}
        return AnthropicModelSettings(
            anthropic_cache_instructions=True,
            extra_body=extra_body,
            extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"},
        )
    return ModelSettings()


@dataclass(frozen=True)
class Route:
    component: str
    spec: str
    model: Model | str
    settings: ModelSettings
    note: str


def route(
    component: Literal["interpreter", "writer", "negotiator", "simulator", "judge"],
    settings: Settings,
    *,
    escalate: bool = False,
) -> Route:
    if escalate and component != "interpreter":
        raise ValueError("só o intérprete escala para o modelo forte")
    spec, effort, note = {
        "interpreter": (
            settings.model_interpreter,
            settings.effort_interpreter,
            "intérprete barato",
        ),
        "writer": (settings.model_writer, settings.effort_writer, "redator"),
        # the negotiator writes the reply too: same model and effort as the writer
        "negotiator": (settings.model_writer, settings.effort_writer, "negociador"),
        "simulator": (settings.model_debtor_simulator, "", "simulador de devedor"),
        "judge": (settings.model_judge, "", "juiz"),
    }[component]
    if escalate:
        spec, note = settings.model_interpreter_strong, "intérprete escalado para o modelo forte"
    return Route(component, spec, create_model(spec, settings), model_settings(spec, effort), note)
