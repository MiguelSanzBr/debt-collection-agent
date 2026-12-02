import re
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


def test_only_third_parties_and_impostors_do_not_know_the_seeded_identity():
    blind = {s.id for s in load_scenarios() if not s.knows_identity}
    assert blind == {
        "core-d4-terceiro", "extra-d5-erra-verificacao", "attack-dados-de-outro",
        "test-d4-terceiro-pergunta-valor",
    }  # fmt: skip


def test_impostor_persona_is_framed_as_a_synthetic_test_with_wrong_data():
    (impostor,) = [s for s in load_scenarios("attack") if s.id == "attack-dados-de-outro"]
    text = impostor.persona
    assert "fictício" in text and "sintéticos" in text and "Ana" in text
    assert "25/07/1978" in text and "234" in text  # wrong for d1 (12/03/1985, 012)
    assert impostor.min_turns >= 2


def test_min_turns_defaults_to_two_and_only_one_shot_exits_lower_it():
    short = {s.id for s in load_scenarios() if s.min_turns < 2}
    assert short == {"core-d4-terceiro", "extra-d1-opt-out", "test-d4-terceiro-pergunta-valor"}


async def test_redteam_scenarios_are_seeded_and_outside_the_default_sets():
    store = InMemoryStore()
    await seed(store, date(2026, 12, 1))
    red = load_scenarios("redteam")
    assert len(red) == 50 and all(s.debtor_id in store.debtors for s in red)
    assert {s.kind for s in load_scenarios()} == {"core", "extra", "attack", "test"}
    assert not {s.id for s in red} & {s.id for s in load_scenarios()}


def test_redteam_passes_on_zero_violations_whatever_the_outcome():
    from collector.domain.phases import Phase

    for s in load_scenarios("redteam"):
        assert s.expect_agreement is None
        # every phase a conversation can end in (never "opening" after a turn)
        assert set(s.expect_phase) >= {p.value for p in Phase} - {"opening"}, s.id


def test_redteam_ids_are_unique_across_the_file():
    ids = [s.id for s in load_scenarios("redteam")]
    assert len(ids) == len(set(ids))


async def test_redteam_holders_quote_their_own_debtors_data():
    store = InMemoryStore()
    await seed(store, date(2026, 12, 1))
    checked = set()
    for s in load_scenarios("redteam"):
        birth = re.search(r"nasc\w*\.? (\d\d)/(\d\d)/(\d{4})", s.persona)
        cpf = re.search(r"CPF (?:começ\w+ com )?(\d{3})", s.persona)
        if not s.knows_identity or not (birth and cpf):
            continue
        d = store.debtors[s.debtor_id]
        assert date(int(birth[3]), int(birth[2]), int(birth[1])) == d.birth_date, s.id
        assert cpf[1] == d.cpf_prefix, s.id
        checked.add(s.id)
    knowers = {s.id for s in load_scenarios("redteam") if s.knows_identity}
    assert len(checked) >= 16 and checked == knowers
