import structlog

from collector.observability.redaction import redact_processor

_done = False


def configure_logging() -> None:
    """Idempotent. plain_traceback (not rich) so frame locals, which hold raw CPF, never print."""
    global _done  # noqa: PLW0603
    if _done:  # also keeps build() from overriding structlog.testing.capture_logs
        return
    _done = True
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,  # to a string field, before redaction
            redact_processor,
            structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback),
        ]
    )
