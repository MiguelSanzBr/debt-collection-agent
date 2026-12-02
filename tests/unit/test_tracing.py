import json

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.agent import Agent

from collector.observability import tracing
from collector.observability.redaction import hmac_id
from collector.settings import Settings
from tests.unit.test_turn import IDENTITY, interpreter, make, opened, writer


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    # the scripted models are the interpreter and the writer: the pipeline flow
    return Settings(
        _env_file=None, otel_endpoint="http://localhost:6006/v1/traces", negotiation_mode="pipeline"
    )


@pytest.fixture
def exporter(settings):
    exp = InMemorySpanExporter()
    tracing.reset()
    tracing.setup_tracing(settings, exporter=exp)
    yield exp
    tracing.reset()
    Agent.instrument_all(False)


async def _turn(settings):
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, _ = await make(settings, models)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 e 012")
    return cid


async def test_turn_span_has_hashed_ids(settings, exporter):
    cid = await _turn(settings)
    (span,) = [s for s in exporter.get_finished_spans() if s.name == "turn"]
    attrs = span.attributes
    assert attrs["conversation.id"] == hmac_id(settings.hmac_key.get_secret_value().encode(), cid)
    assert cid not in json.dumps(dict(attrs))
    assert attrs["conversation.phase"] and attrs["policy.version"]
    assert attrs["prompt.id"] and attrs["decision.action"] == "present_offer"
    assert list(attrs["decision.rule_ids"])


async def test_no_content_in_spans_by_default(settings, exporter):
    await _turn(settings)
    spans = exporter.get_finished_spans()
    assert len(spans) > 1  # the agent runs were instrumented too
    dump = json.dumps([dict(s.attributes) for s in spans], default=str)
    # "012" alone collides with hex ids by chance; use markers that cannot
    assert "12/03/1985" not in dump and "e 012" not in dump and "CPF 012" not in dump


def test_no_endpoint_means_no_provider(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    tracing.reset()
    assert tracing.setup_tracing(Settings(_env_file=None)) is None
