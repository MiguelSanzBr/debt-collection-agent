import dataclasses
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    TypeDecorator,
    event,
    false,
    select,
    text,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from collector.domain.models import (
    Agreement,
    AuditEvent,
    Conversation,
    Debt,
    Debtor,
    DecisionRow,
    Message,
    Proposal,
    UsageRow,
)
from collector.domain.money import Money
from collector.domain.offers import Option
from collector.domain.phases import TERMINAL, Phase


class UtcDateTime(TypeDecorator[Any]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class MoneyCents(TypeDecorator[Any]):
    impl = Integer
    cache_ok = True

    def process_bind_param(self, value: Money | None, dialect: Any) -> int | None:
        return None if value is None else value.cents

    def process_result_value(self, value: int | None, dialect: Any) -> Money | None:
        return None if value is None else Money(value)


class PhaseType(TypeDecorator[Any]):
    impl = String
    cache_ok = True

    def process_bind_param(self, value: Phase | None, dialect: Any) -> str | None:
        return None if value is None else value.value

    def process_result_value(self, value: str | None, dialect: Any) -> Phase | None:
        return None if value is None else Phase(value)


class StrTuple(TypeDecorator[Any]):
    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: tuple[str, ...] | None, dialect: Any) -> list[str] | None:
        return None if value is None else list(value)

    def process_result_value(self, value: list[str] | None, dialect: Any) -> tuple[str, ...] | None:
        return None if value is None else tuple(value)


def _option_to_json(value: Option) -> dict[str, Any]:
    return {
        **dataclasses.asdict(value),
        "discount": str(value.discount),
        "total": value.total.cents,
        "down_payment": value.down_payment.cents,
        "installments": [m.cents for m in value.installments],
    }


def _option_from_json(value: dict[str, Any]) -> Option:
    return Option(
        **{
            **value,
            "discount": Decimal(value["discount"]),
            "total": Money(value["total"]),
            "down_payment": Money(value["down_payment"]),
            "installments": tuple(Money(c) for c in value["installments"]),
        }
    )


class OptionJson(TypeDecorator[Any]):
    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: Option | None, dialect: Any) -> dict[str, Any] | None:
        return None if value is None else _option_to_json(value)

    def process_result_value(self, value: dict[str, Any] | None, dialect: Any) -> Option | None:
        return None if value is None else _option_from_json(value)


class OptionsJson(TypeDecorator[Any]):
    impl = JSON
    cache_ok = True

    def process_bind_param(
        self, value: tuple[Option, ...] | None, dialect: Any
    ) -> list[dict[str, Any]] | None:
        return None if value is None else [_option_to_json(o) for o in value]

    def process_result_value(
        self, value: list[dict[str, Any]] | None, dialect: Any
    ) -> tuple[Option, ...] | None:
        return None if value is None else tuple(_option_from_json(o) for o in value)


metadata = MetaData()

debtors = Table(
    "debtors",
    metadata,
    Column("id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("first_name", String, nullable=False),
    Column("cpf_prefix", String, nullable=False),
    Column("birth_date", Date, nullable=False),
    Column("opted_out", Boolean, nullable=False),
    Column("locked_until", UtcDateTime),
)
debts = Table(
    "debts",
    metadata,
    Column("id", String, primary_key=True),
    Column("debtor_id", ForeignKey("debtors.id"), nullable=False, index=True),
    Column("creditor", String, nullable=False),
    Column("creditor_cnpj", String, nullable=False),
    Column("contract", String, nullable=False),
    Column("principal", MoneyCents, nullable=False),
    Column("due_date", Date, nullable=False),
    Column("status", String, nullable=False),
)
conversations = Table(
    "conversations",
    metadata,
    Column("id", String, primary_key=True),
    Column("debtor_id", ForeignKey("debtors.id"), nullable=False),
    Column("phase", PhaseType, nullable=False),
    Column("turn", Integer, nullable=False),
    Column("verification_attempts", Integer, nullable=False),
    Column("offer_step", Integer, nullable=False),
    Column("offer_step_turn", Integer, nullable=False),
    Column("presented_options", OptionsJson, nullable=False),
    Column("vulnerable", Boolean, nullable=False),
    Column("outcome", String),
    Column("created_at", UtcDateTime, nullable=False),
    Column("closed_at", UtcDateTime),
    Column("birth_confirmed", Boolean, nullable=False, server_default=false()),
    Column("cpf_confirmed", Boolean, nullable=False, server_default=false()),
)
# one active conversation per debtor, enforced by the database: the check in TurnService.open
# reads before it writes, so two concurrent opens on Postgres could both pass it
# shortcut: init_db (create_all) does not add this index to a SQLite file created before it;
# `collector seed --reset` recreates the tables, Postgres gets it from migration 0002
_ACTIVE = text("phase NOT IN (" + ", ".join(f"'{p.value}'" for p in sorted(TERMINAL)) + ")")
Index(
    "uq_conversations_active_debtor", conversations.c.debtor_id, unique=True,
    postgresql_where=_ACTIVE, sqlite_where=_ACTIVE,
)  # fmt: skip
messages = Table(
    "messages",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("conversation_id", ForeignKey("conversations.id"), nullable=False, index=True),
    Column("turn", Integer, nullable=False),
    Column("role", String, nullable=False),
    Column("content", String, nullable=False),
    Column("trace_id", String, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
    Column("raw", String),
)
events = Table(
    "events",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("conversation_id", ForeignKey("conversations.id"), nullable=False, index=True),
    Column("trace_id", String, nullable=False, index=True),
    Column("turn", Integer, nullable=False),
    Column("kind", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
)
proposals = Table(
    "proposals",
    metadata,
    Column("id", String, primary_key=True),
    Column("conversation_id", ForeignKey("conversations.id"), nullable=False, index=True),
    Column("debt_ids", StrTuple, nullable=False),
    Column("option", OptionJson, nullable=False),
    Column("first_due", Date, nullable=False),
    Column("policy_version", String, nullable=False),
    Column("prompt_id", String, nullable=False),
    Column("created_turn", Integer, nullable=False),
    Column("expires_at", UtcDateTime, nullable=False),
    Column("status", String, nullable=False),
)
agreements = Table(
    "agreements",
    metadata,
    Column("id", String, primary_key=True),
    Column("proposal_id", ForeignKey("proposals.id"), nullable=False, unique=True),
    Column("status", String, nullable=False),
    Column("pix_code", String, nullable=False),
    Column("down_payment_due", Date, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
)
usage = Table(
    "usage",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("trace_id", String, nullable=False, index=True),
    Column("conversation_id", ForeignKey("conversations.id"), nullable=False, index=True),
    Column("turn", Integer, nullable=False),
    Column("component", String, nullable=False),
    Column("model_spec", String, nullable=False),
    Column("prompt_id", String, nullable=False),
    Column("policy_version", String, nullable=False),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cache_read_tokens", Integer, nullable=False),
    Column("cache_write_tokens", Integer, nullable=False),
    Column("cost_micro_usd", Integer, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
)
decisions = Table(
    "decisions",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("conversation_id", ForeignKey("conversations.id"), nullable=False, index=True),
    Column("turn", Integer, nullable=False),
    Column("trace_id", String, nullable=False, index=True),
    Column("action", String, nullable=False),
    Column("rule_ids", StrTuple, nullable=False),
    Column("explanation", String, nullable=False),
    Column("inputs", JSON, nullable=False),
    Column("facts", JSON, nullable=False),
    Column("signals", JSON, nullable=False),
    Column("interpreter_model", String, nullable=False),
    Column("router_note", String, nullable=False),
    Column("policy_version", String, nullable=False),
    Column("engine_version", String, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
)


BUSY_TIMEOUT_MS = 120_000


def make_engine(url: str) -> AsyncEngine:
    engine = create_async_engine(url)
    if engine.dialect.name != "sqlite":
        # Postgres: locks por linha e MVCC; "immediate" não tem equivalente e vira no-op
        return engine

    # pysqlite recipe: the driver's implicit BEGIN would let a SAVEPOINT commit the transaction
    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        # shortcut: SQLite tem um escritor por vez e o turno segura o lock durante as chamadas ao
        # LLM, então turnos simultâneos entram na fila; em Postgres (DATABASE_URL=postgresql+...)
        # o lock global some e só a trava por conversa serializa, então turnos de conversas
        # diferentes rodam em paralelo
        dbapi_connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        dbapi_connection.execute("PRAGMA foreign_keys=ON")
        dbapi_connection.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(conn: Any) -> None:
        # immediate takes the write lock up front, so the busy timeout applies (no BUSY_SNAPSHOT)
        immediate = conn.get_execution_options().get("immediate")
        conn.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

    return engine


# create_all só para dev/testes (SQLite); em Postgres o esquema vem do `collector migrate`
async def init_db(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)


def _values(row: Any) -> dict[str, Any]:
    values = {f.name: getattr(row, f.name) for f in dataclasses.fields(row)}
    for name, value in values.items():
        if isinstance(value, datetime) and value.tzinfo is None:
            raise ValueError(f"naive datetime in {name}")
    return values


def _upsert(table: Table, row: Any, dialect: str) -> Any:
    values = _values(row)
    rest = {k: v for k, v in values.items() if k != "id"}
    insert = (postgresql if dialect == "postgresql" else sqlite).insert
    return insert(table).values(**values).on_conflict_do_update(index_elements=["id"], set_=rest)


class SqlStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session
        self._dialect = session.get_bind().dialect.name

    async def _one[T](self, cls: type[T], table: Table, id: str) -> T | None:
        return next(iter(await self._many(cls, select(table).where(table.c.id == id))), None)

    async def _many[T](self, cls: type[T], stmt: Any) -> list[T]:
        fields = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
        rows = (await self._s.execute(stmt)).mappings()
        return [cls(**{k: v for k, v in r.items() if k in fields}) for r in rows]

    async def _list_by[T](self, cls: type[T], table: Table, **filters: str | None) -> list[T]:
        stmt = select(table).order_by(table.c.seq)
        for column, value in filters.items():
            if value is not None:
                stmt = stmt.where(table.c[column] == value)
        return await self._many(cls, stmt)

    async def get_debtor(self, debtor_id: str) -> Debtor | None:
        return await self._one(Debtor, debtors, debtor_id)

    async def save_debtor(self, debtor: Debtor) -> None:
        await self._s.execute(_upsert(debtors, debtor, self._dialect))

    async def list_debts(self, debtor_id: str, for_update: bool = False) -> list[Debt]:
        stmt = (
            select(debts)
            .where(debts.c.debtor_id == debtor_id)
            .order_by(debts.c.due_date, debts.c.id)
        )
        # FOR UPDATE on Postgres; SQLite has no row locks (its write lock already serializes)
        return await self._many(Debt, stmt.with_for_update() if for_update else stmt)

    async def save_debt(self, debt: Debt) -> None:
        await self._s.execute(_upsert(debts, debt, self._dialect))

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        return await self._one(Conversation, conversations, conversation_id)

    async def list_conversations(self, outcome: str | None = None) -> list[Conversation]:
        stmt = select(conversations).order_by(conversations.c.created_at, conversations.c.id)
        if outcome is not None:
            stmt = stmt.where(conversations.c.outcome == outcome)
        return await self._many(Conversation, stmt)

    async def save_conversation(self, conversation: Conversation) -> None:
        await self._s.execute(_upsert(conversations, conversation, self._dialect))

    async def add_message(self, message: Message) -> None:
        await self._s.execute(messages.insert().values(**_values(message)))

    async def list_messages(self, conversation_id: str) -> list[Message]:
        stmt = (
            select(messages)
            .where(messages.c.conversation_id == conversation_id)
            .order_by(
                messages.c.turn,
                messages.c.created_at,
                messages.c.role == "agent",
                messages.c.seq,
            )
        )
        return await self._many(Message, stmt)

    async def add_event(self, event: AuditEvent) -> None:
        await self._s.execute(events.insert().values(**_values(event)))

    async def list_events(
        self, conversation_id: str | None = None, trace_id: str | None = None
    ) -> list[AuditEvent]:
        return await self._list_by(
            AuditEvent, events, conversation_id=conversation_id, trace_id=trace_id
        )

    async def save_proposal(self, proposal: Proposal) -> None:
        await self._s.execute(_upsert(proposals, proposal, self._dialect))

    async def get_proposal(self, proposal_id: str) -> Proposal | None:
        return await self._one(Proposal, proposals, proposal_id)

    async def open_proposal(self, conversation_id: str) -> Proposal | None:
        # shortcut: desempate por rowid (inserção) só no SQLite; em Postgres cai para id DESC, que
        # não é ordem de inserção; trocar por coluna seq se duas abertas no mesmo turno existirem
        tiebreak = (
            text("proposals.rowid DESC") if self._dialect == "sqlite" else proposals.c.id.desc()
        )
        stmt = (
            select(proposals)
            .where(proposals.c.conversation_id == conversation_id, proposals.c.status == "open")
            .order_by(proposals.c.created_turn.desc(), tiebreak)
            .limit(1)
        )
        return next(iter(await self._many(Proposal, stmt)), None)

    async def create_agreement(self, agreement: Agreement) -> Agreement:
        by_proposal = select(agreements).where(agreements.c.proposal_id == agreement.proposal_id)
        if existing := next(iter(await self._many(Agreement, by_proposal)), None):
            return existing
        if await self.get_agreement(agreement.id):
            raise ValueError(f"agreement {agreement.id} belongs to another proposal")
        try:
            async with self._s.begin_nested():
                await self._s.execute(agreements.insert().values(**_values(agreement)))
        except IntegrityError:  # another session created it between the select and the insert
            if existing := next(iter(await self._many(Agreement, by_proposal)), None):
                return existing
            raise
        return agreement

    async def get_agreement(self, agreement_id: str) -> Agreement | None:
        return await self._one(Agreement, agreements, agreement_id)

    async def agreement_for_proposal(self, proposal_id: str) -> Agreement | None:
        stmt = select(agreements).where(agreements.c.proposal_id == proposal_id)
        return next(iter(await self._many(Agreement, stmt)), None)

    async def save_agreement(self, agreement: Agreement) -> None:
        await self._s.execute(_upsert(agreements, agreement, self._dialect))

    async def add_usage(self, usage_row: UsageRow) -> None:
        await self._s.execute(usage.insert().values(**_values(usage_row)))

    async def list_usage(
        self, trace_id: str | None = None, conversation_id: str | None = None
    ) -> list[UsageRow]:
        return await self._list_by(
            UsageRow, usage, conversation_id=conversation_id, trace_id=trace_id
        )

    async def add_decision(self, decision: DecisionRow) -> None:
        await self._s.execute(decisions.insert().values(**_values(decision)))

    async def list_decisions(
        self, conversation_id: str | None = None, trace_id: str | None = None
    ) -> list[DecisionRow]:
        return await self._list_by(
            DecisionRow, decisions, conversation_id=conversation_id, trace_id=trace_id
        )

    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()


def store_factory(
    engine: AsyncEngine, immediate: bool = False
) -> Callable[[], AbstractAsyncContextManager[SqlStore]]:
    bind = engine.execution_options(immediate=True) if immediate else engine

    @asynccontextmanager
    async def open_store():  # type: ignore[no-untyped-def]
        async with AsyncSession(bind, expire_on_commit=False) as session:
            yield SqlStore(session)

    return open_store
