from datetime import UTC, date, datetime

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql, sqlite

from alembic import command
from collector.domain.models import Debtor
from collector.infra.migrations import alembic_config
from collector.infra.sql_store import _upsert, debtors, metadata

# testes síncronos: o env.py do Alembic abre o próprio loop com asyncio.run


def _url(tmp_path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path / 'm.db'}"


def test_migration_matches_metadata(tmp_path):
    command.upgrade(alembic_config(_url(tmp_path)), "head")
    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), metadata) == []


def test_upgrade_and_downgrade(tmp_path):
    cfg = alembic_config(_url(tmp_path))
    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    command.upgrade(cfg, "head")
    assert set(metadata.tables) <= set(inspect(engine).get_table_names())
    command.downgrade(cfg, "base")
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}


def test_upsert_is_dialect_aware():
    row = Debtor("d1", "Maria Silva", "Maria", "123", date(1985, 3, 12), False,
                 datetime(2026, 12, 1, tzinfo=UTC))  # fmt: skip
    for dialect in (sqlite.dialect(), postgresql.dialect()):
        sql = str(_upsert(debtors, row, dialect.name).compile(dialect=dialect))
        assert "ON CONFLICT (id) DO UPDATE" in sql
    assert type(_upsert(debtors, row, "postgresql")).__module__.endswith("postgresql.dml")


def test_migration_keeps_one_active_conversation_per_debtor(tmp_path):
    command.upgrade(alembic_config(_url(tmp_path)), "head")
    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    unique = [i for i in inspect(engine).get_indexes("conversations") if i["unique"]]
    assert [i["column_names"] for i in unique] == [["debtor_id"]]
