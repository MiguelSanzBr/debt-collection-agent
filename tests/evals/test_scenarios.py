from datetime import date

from collector.infra.seed import seed
from evals.scenario import load_scenarios
from tests.fakes import InMemoryStore


async def test_all_scenarios_reference_seeded_debtors():
    store = InMemoryStore()
    await seed(store, date(2026, 12, 1))
    scenarios = load_scenarios()
    assert scenarios and all(s.debtor_id in store.debtors for s in scenarios)
    assert len({s.id for s in scenarios}) == len(scenarios)


def test_scenario_sets():
    assert [s.kind for s in load_scenarios()][:6] == ["core"] * 6
    assert len(load_scenarios("core")) == 6
    assert len(load_scenarios("extra")) == 5
    assert len(load_scenarios("attack")) == 6
    assert load_scenarios("test") == []  # written blind in Task 6.5
