from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import structlog
from pydantic_ai.models import Model
from sqlalchemy.ext.asyncio import AsyncEngine

from collector.domain.clock import Clock, FixedClock, ShiftedClock, SystemClock
from collector.domain.policy import Policy, load_policy
from collector.infra.payment import MockPayment
from collector.infra.sql_store import SqlStore, init_db, make_engine, metadata, store_factory
from collector.observability.logging import configure_logging
from collector.observability.tracing import setup_tracing
from collector.settings import Settings, load_targets
from collector.turn import TurnService
from collector.versioning import resolve
from collector.voice.voicebox import Voice, voicebox


@dataclass
class Container:
    settings: Settings
    turns: TurnService
    store_factory: Callable[[], AbstractAsyncContextManager[SqlStore]]
    policy: Policy
    clock: Clock
    engine: AsyncEngine
    write_store_factory: Callable[[], AbstractAsyncContextManager[SqlStore]]
    voice: Voice


log = structlog.get_logger(__name__)

# shortcut: assume um checkout do código-fonte; ao empacotar como wheel, mover para dados do pacote
ROOT = Path(__file__).resolve().parents[2]


def _demo_if_no_key(settings: Settings) -> Settings:
    names = ("model_interpreter", "model_interpreter_strong", "model_writer")
    if settings.anthropic_api_key or not any(
        getattr(settings, n).startswith("anthropic:") for n in names
    ):
        return settings
    log.warning("demo_mode_no_api_key", hint="sem ANTHROPIC_API_KEY; respostas de roteiro, sem LLM")
    return settings.model_copy(update={n: "demo" for n in names})


async def build(
    settings: Settings, models: dict[str, Model] | None = None, clock: Clock | None = None
) -> Container:
    configure_logging()
    settings = _demo_if_no_key(settings)
    setup_tracing(settings)
    engine = make_engine(settings.database_url)
    if engine.dialect.name == "sqlite":  # dev/testes; Postgres usa `collector migrate`
        await init_db(engine)
    factory = store_factory(engine)
    write_factory = store_factory(engine, immediate=True)
    injected = clock is not None  # an injected clock (evals) is final: no dev offset on top
    clock = clock or SystemClock()
    if settings.clock_fixed and not injected:
        log.warning("clock_fixed_active", at=settings.clock_fixed.isoformat())
        clock = FixedClock(settings.clock_fixed)
    elif (
        settings.clock_offset_hours and not injected
    ):  # só dev; sem exigir o sandbox, o chat da CLI também usa
        log.warning("clock_offset_active", hours=settings.clock_offset_hours)
        clock = ShiftedClock(clock, timedelta(hours=settings.clock_offset_hours))
    policy = load_policy(resolve(ROOT / "policies" / "retail", settings.policy_version))
    turns = TurnService(
        write_factory, clock, MockPayment(), policy, settings, load_targets(ROOT / "targets.yaml"),
        ROOT / "prompts", models=models,
    )  # fmt: skip
    return Container(
        settings, turns, factory, policy, clock, engine, write_factory, voicebox(settings)
    )


# shortcut: reset é só dev/SQLite; em Postgres não limpa alembic_version, usar down/up do compose
async def reset(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.drop_all)
    await init_db(engine)
    await engine.dispose()
