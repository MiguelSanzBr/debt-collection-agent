from pathlib import Path

from collector.bootstrap import build
from collector.domain.clock import ShiftedClock, SystemClock
from collector.settings import Settings


async def test_zero_offset_uses_system_clock(tmp_path: Path) -> None:
    container = await build(Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 't.db'}"))
    assert isinstance(container.clock, SystemClock)
    assert not isinstance(container.clock, ShiftedClock)
    await container.engine.dispose()
