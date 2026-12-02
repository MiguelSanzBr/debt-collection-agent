import pytest
from pydantic_ai.models.openai import OpenAIChatModel

from collector.llm import Route, create_model, model_settings, route
from collector.settings import Settings, load_targets


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None)


def test_route_interpreter_cheap_by_default(settings):
    r = route("interpreter", settings)
    assert isinstance(r, Route)
    assert r.spec == settings.model_interpreter == "anthropic:claude-haiku-5-5"
    assert r.settings["extra_body"] == {"output_config": {"effort": "low"}}
    assert "barato" in r.note


def test_route_interpreter_escalates_to_strong(settings):
    r = route("interpreter", settings, escalate=True)
    assert r.spec == settings.model_interpreter_strong
    assert "forte" in r.note


def test_route_writer_uses_writer_model(settings):
    r = route("writer", settings)
    assert r.spec == settings.model_writer
    assert r.settings["extra_body"] == {"output_config": {"effort": "medium"}}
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
    assert "runtime" in load_targets()
