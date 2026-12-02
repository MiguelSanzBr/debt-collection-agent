import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.bootstrap import build
from collector.domain.models import Debtor
from collector.domain.phases import Phase
from collector.infra.seed import seed
from collector.infra.sql_store import init_db, make_engine, store_factory
from collector.settings import Settings
from collector.turn import TurnResult
from tests.fakes import FixedClock

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # terça 12:00 em São Paulo
DEBTORS = [f"d{n}" for n in range(1, 9)]


def interpret(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    args = {"intent": "provide_identity", "birth_date": "12/03/1985", "cpf_prefix": "012"}
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


def write(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))  # type: ignore[union-attr]
    facts = json.loads(str(prompt.content))["facts"]
    return ModelResponse(parts=[TextPart(" ".join(facts.values()) or "ok")])


async def test_concurrent_turns_on_different_conversations_do_not_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'c.db'}")
    monkeypatch.setattr("collector.bootstrap.SystemClock", lambda: FixedClock(NOW))
    models = {"interpreter": FunctionModel(interpret), "writer": FunctionModel(write)}
    container = await build(Settings(), models)
    async with container.store_factory() as store:
        await seed(store, NOW.date())
    turns = container.turns

    opened = await asyncio.gather(*(turns.open(d) for d in DEBTORS))
    assert all(isinstance(o, TurnResult) for o in opened)
    ids = [o.conversation_id for o in opened if isinstance(o, TurnResult)]
    assert len(set(ids)) == len(DEBTORS)

    handled = await asyncio.gather(*(turns.handle(i, "12/03/1985 e 012") for i in ids))
    assert all(isinstance(h.phase, Phase) for h in handled)
    await container.engine.dispose()


async def test_immediate_writer_and_deferred_reader_coexist(tmp_path: Path) -> None:
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'w.db'}")
    await init_db(engine)
    async with store_factory(engine)() as store:
        await store.save_debtor(
            Debtor("d1", "Ana Lima", "Ana", "012", date(1985, 3, 12), False, None)
        )
        await store.commit()
    async with store_factory(engine, immediate=True)() as writer, store_factory(engine)() as reader:
        await writer.save_debtor(
            Debtor("d2", "Bia Lima", "Bia", "345", date(1990, 1, 1), False, None)
        )
        assert await reader.get_debtor("d1") is not None  # committed snapshot
        assert await reader.get_debtor("d2") is None  # writer not committed yet
        await writer.commit()
    await engine.dispose()


async def test_racing_open_is_refused_by_the_unique_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collector.infra.sql_store import SqlStore

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'r.db'}")
    monkeypatch.setattr("collector.bootstrap.SystemClock", lambda: FixedClock(NOW))
    container = await build(Settings())
    async with container.store_factory() as store:
        await seed(store, NOW.date())
    assert isinstance(await container.turns.open("d1"), TurnResult)

    async def stale(self, outcome=None):  # a racing open read before the first one committed
        return []

    monkeypatch.setattr(SqlStore, "list_conversations", stale)
    assert await container.turns.open("d1") == ["conversation_already_open"]
    assert isinstance(await container.turns.open("d2"), TurnResult)  # the session still works
    await container.engine.dispose()
