from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.models import Model

from collector.domain.clock import SystemClock
from collector.domain.policy import Policy, load_policy
from collector.infra.payment import MockPayment
from collector.infra.sql_store import init_db, make_engine, store_factory
from collector.settings import Settings, load_targets
from collector.turn import TurnService
from collector.versioning import resolve


@dataclass
class Container:
    settings: Settings
    turns: TurnService
    store_factory: Any
    policy: Policy


async def build(settings: Settings, models: dict[str, Model] | None = None) -> Container:
    engine = make_engine(settings.database_url)
    await init_db(engine)
    factory = store_factory(engine)
    policy = load_policy(resolve(Path("policies/retail"), settings.policy_version))
    turns = TurnService(
        factory, SystemClock(), MockPayment(), policy, settings, load_targets(),
        Path("prompts"), models=models,
    )  # fmt: skip
    return Container(settings, turns, factory, policy)
