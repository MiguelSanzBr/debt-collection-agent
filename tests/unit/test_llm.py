from pathlib import Path

import pytest
from pydantic import SecretStr
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel

from collector.llm import Route, create_model, model_settings, route
from collector.settings import Settings, load_targets

ROOT = Path(__file__).parents[2]


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def test_route_interpreter_cheap_by_default(settings):
    r = route("interpreter", settings)
    assert isinstance(r, Route)
    assert r.spec == settings.model_interpreter == "anthropic:claude-haiku-5-5"
    assert r.settings["extra_body"] == {"fallbacks": "default", "output_config": {"effort": "low"}}
    assert "barato" in r.note


def test_route_interpreter_escalates_to_strong(settings):
    r = route("interpreter", settings, escalate=True)
    assert r.spec == settings.model_interpreter_strong
    assert "forte" in r.note


def test_route_writer_uses_writer_model(settings):
    r = route("writer", settings)
    assert r.spec == settings.model_writer
    assert r.settings["extra_body"] == {
        "fallbacks": "default",
        "output_config": {"effort": "medium"},
    }
    assert r.settings["anthropic_cache_instructions"] is True


def test_escalate_only_for_interpreter(settings):
    with pytest.raises(ValueError):
        route("writer", settings, escalate=True)


def test_local_spec_uses_openai_compatible_provider(settings):
    r = route("simulator", settings)
    assert isinstance(r.model, OpenAIChatModel)
    assert r.model.model_name == "gpt-oss-20b"
    assert str(r.model.client.base_url).startswith(settings.local_llm_base_url)
    assert r.settings == {}
    assert route("judge", settings).spec == "local:gpt-oss-20b"


def test_vendor_spec_passthrough(settings):
    assert create_model("openai:gpt-5", settings) == "openai:gpt-5"
    assert create_model("anthropic:claude-opus-5-5", settings) == "anthropic:claude-opus-5-5"
    assert model_settings("google-gla:gemini-3", "low") == {}


def test_load_targets():
    assert "runtime" in load_targets(ROOT / "targets.yaml")


def test_anthropic_spec_uses_key_from_settings(settings):
    keyed = settings.model_copy(update={"anthropic_api_key": SecretStr("sk-test")})
    model = create_model("anthropic:claude-opus-5-5", keyed)
    assert isinstance(model, AnthropicModel)
    assert model.model_name == "claude-opus-5-5"


def test_empty_effort_keeps_only_fallback():
    assert model_settings("anthropic:claude-opus-5-5", "")["extra_body"] == {"fallbacks": "default"}


def test_anthropic_settings_carry_fallback():
    s = model_settings("anthropic:claude-opus-5-5", "low")
    assert s["extra_body"]["fallbacks"] == "default"
    assert s["extra_headers"] == {"anthropic-beta": "server-side-fallback-2026-07-01"}


def test_fallback_is_anthropic_only():
    assert model_settings("local:gpt-oss-20b", "low") == {}


@pytest.mark.live
async def test_live_fallback_does_not_400(monkeypatch):
    from pydantic_ai import Agent, models

    models.ALLOW_MODEL_REQUESTS = True
    settings = Settings(_env_file=".env")
    r = route("interpreter", settings)
    agent = Agent(r.model, model_settings=r.settings)
    assert (await agent.run("Responda apenas: ok")).output


def test_escalation_keeps_interpreter_effort(settings):
    r = route("interpreter", settings, escalate=True)
    assert r.settings["extra_body"] == {"fallbacks": "default", "output_config": {"effort": "low"}}
