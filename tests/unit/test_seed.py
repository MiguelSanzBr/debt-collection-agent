from datetime import date, datetime
from pathlib import Path

from collector.domain.clock import BUSINESS_TZ
from collector.domain.eligibility import debt_reasons, opening_reasons
from collector.domain.money import Money
from collector.domain.offers import band_for
from collector.domain.policy import load_policy
from collector.infra.payment import MockPayment
from collector.infra.seed import SCENARIO_HINTS, seed
from tests.fakes import InMemoryStore

POLICY = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
TODAY = date(2026, 12, 1)


async def test_seed_covers_scenarios():
    store = InMemoryStore()
    await seed(store, TODAY)
    assert sorted(store.debtors) == sorted(f"d{i}" for i in range(1, 11))
    assert set(SCENARIO_HINTS) == set(store.debtors)
    assert len({d.birth_date for d in store.debtors.values()}) == 10
    assert len({d.cpf_prefix for d in store.debtors.values()}) == 10
    assert "012" in {d.cpf_prefix for d in store.debtors.values()}
    assert len(await store.list_debts("d2")) == 2
    assert len(await store.list_debts("d10")) == 2
    (d1,) = await store.list_debts("d1")
    assert (d1.principal, d1.due_date, d1.creditor) == (
        Money(1000_00),
        date(2025, 10, 27),
        "Loja Exemplo",
    )
    now = datetime(2026, 12, 1, 12, 0, tzinfo=BUSINESS_TZ)
    for debtor_id in store.debtors:
        dues = [d.due_date for d in await store.list_debts(debtor_id)]
        reasons = opening_reasons(dues, False, now, POLICY)
        assert ("no_eligible_debt" in reasons) == (debtor_id == "d9"), debtor_id


# debtor -> per debt (due-date order): None when prescribed, else the delay band's min_days
EXPECTED_BANDS = {
    "d1": [365],
    "d2": [731, 365],
    "d3": [1096],
    "d4": [365],
    "d5": [365],
    "d6": [365],
    "d7": [365],
    "d8": [731],
    "d9": [None],
    "d10": [None, 731],
}


async def test_seed_debts_land_in_the_intended_bands():
    store = InMemoryStore()
    await seed(store, TODAY)
    for debtor_id, expected in EXPECTED_BANDS.items():
        got = []
        for debt in await store.list_debts(debtor_id):
            reasons = debt_reasons(debt.due_date, TODAY, POLICY)
            if reasons:
                assert reasons == ["prescribed"], debt.id
                got.append(None)
            else:
                got.append(band_for((TODAY - debt.due_date).days, POLICY).min_days)
        assert got == expected, debtor_id


async def test_mock_payment_is_deterministic_pix():
    code = await MockPayment().create_charge("a1", Money(10_00), date(2026, 12, 10))
    assert code == await MockPayment().create_charge("a1", Money(10_00), date(2026, 12, 10))
    assert code.startswith("000201") and "a1" in code
