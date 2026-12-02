import asyncio

from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from collector.infra.sql_store import metadata
from collector.settings import Settings

url = context.config.attributes.get("url") or Settings().database_url


def run_migrations(connection):
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        await conn.run_sync(run_migrations)
    await engine.dispose()


asyncio.run(main())
