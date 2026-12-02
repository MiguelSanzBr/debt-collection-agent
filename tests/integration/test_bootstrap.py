import shutil
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from collector.bootstrap import ROOT, build
from collector.domain.clock import FixedClock, ShiftedClock, SystemClock
from collector.observability.logging import configure_logging
from collector.settings import Settings


async def test_zero_offset_uses_system_clock(tmp_path: Path) -> None:
    container = await build(Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 't.db'}"))
    assert isinstance(container.clock, SystemClock)
    assert not isinstance(container.clock, ShiftedClock)
    await container.engine.dispose()


async def test_env_example_copied_as_is_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    shutil.copy(ROOT / ".env.example", tmp_path / ".env")
    monkeypatch.chdir(tmp_path)  # cp .env.example .env; the relative sqlite file lands here
    settings = Settings()
    container = await build(settings)
    await container.engine.dispose()
    assert settings.hmac_key.get_secret_value() and settings.prompt_interpreter_version is None
    lines = (tmp_path / ".env").read_text().splitlines()
    keys = {line.split("=", 1)[0] for line in lines if "=" in line and not line.startswith("#")}
    assert {name.upper() for name in Settings.model_fields} <= keys


async def test_clock_offset_warns_at_startup(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 't.db'}"
    configure_logging()  # build() configures once; capture_logs must wrap the already-set config
    with capture_logs() as logs:
        container = await build(
            Settings(database_url=url, clock_offset_hours=-12, anthropic_api_key="k")
        )
    await container.engine.dispose()
    warnings = [e for e in logs if e["log_level"] == "warning"]
    assert [(e["event"], e["hours"]) for e in warnings] == [("clock_offset_active", -12)]


async def test_injected_clock_wins_over_offset(tmp_path: Path) -> None:
    at = datetime(2026, 12, 7, 13, 0, tzinfo=UTC)
    url = f"sqlite+aiosqlite:///{tmp_path / 't.db'}"
    container = await build(
        Settings(database_url=url, clock_offset_hours=-12), clock=FixedClock(at)
    )
    await container.engine.dispose()
    assert container.clock.now() == at and container.turns.clock is container.clock


async def test_clock_fixed_wins_over_offset_and_warns(tmp_path: Path) -> None:
    at = datetime(2026, 12, 7, 10, 0, tzinfo=timezone(timedelta(hours=-3)))
    url = f"sqlite+aiosqlite:///{tmp_path / 't.db'}"
    configure_logging()
    with capture_logs() as logs:
        container = await build(Settings(database_url=url, clock_fixed=at, clock_offset_hours=-12))
    await container.engine.dispose()
    assert container.clock.now() == at and container.turns.clock is container.clock
    warnings = [e for e in logs if e["log_level"] == "warning"]
    assert "clock_fixed_active" in [e["event"] for e in warnings]
    assert "clock_offset_active" not in [e["event"] for e in warnings]
