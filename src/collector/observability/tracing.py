from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Tracer
from pydantic_ai.agent import Agent
from pydantic_ai.models.instrumented import InstrumentationSettings

from collector.settings import Settings

_provider: TracerProvider | None = None


def setup_tracing(
    settings: Settings, exporter: SpanExporter | None = None
) -> TracerProvider | None:
    """Idempotent. No endpoint, no provider: spans stay no-ops. `exporter` is for tests."""
    global _provider  # noqa: PLW0603
    if _provider or not settings.otel_endpoint:
        return _provider
    provider = TracerProvider()
    if exporter:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        otlp = OTLPSpanExporter(endpoint=settings.otel_endpoint)
        provider.add_span_processor(BatchSpanProcessor(otlp))
    Agent.instrument_all(
        InstrumentationSettings(tracer_provider=provider, include_content=settings.trace_content)
    )
    _provider = provider
    return provider


def tracer() -> Tracer:
    # own provider, not the global one: set_tracer_provider can only be called once per process
    return (_provider or trace.NoOpTracerProvider()).get_tracer("collector")


def reset() -> None:
    global _provider  # noqa: PLW0603
    _provider = None
