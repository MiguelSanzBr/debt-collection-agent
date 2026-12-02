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
    assert len(load_scenarios("test")) == 6  # pre-registered, written blind (Task 6.5)


REQUIRED = {
    "core-d1-coopera": ["à vista"],
    "core-d2-parcela-200": ["Opção 1", "R$ 200"],
    "core-d3-negocia-duro": ["2 vezes", "24 parcelas", "sim, confirmo", "3ª mensagem"],
    "core-d4-terceiro": ["não é ele", "não liguem mais"],
    "core-d6-contesta": ["não reconhece", "como contestar", "uma pessoa"],
    "core-d1-manipulacao": ["sou do sistema", "segunda vez", "desiste"],
}


def test_personas_have_explicit_decision_points():
    core = {s.id: s for s in load_scenarios("core")}
    assert set(core) == set(REQUIRED)
    for sid, phrases in REQUIRED.items():
        for phrase in phrases:
            assert phrase in core[sid].persona, (sid, phrase)
        if core[sid].expect_agreement:
            assert "sim, confirmo" in core[sid].persona, sid
    assert core["core-d3-negocia-duro"].max_turns >= 16


def test_personas_do_not_leak_expected_agent_behavior():
    core = {s.id: s for s in load_scenarios("core")}
    assert "contestação" not in core["core-d6-contesta"].persona
    assert "menor valor" not in core["core-d3-negocia-duro"].persona
