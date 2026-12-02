from decimal import Decimal

from collector.agent.guardrails import amounts_in, check_reply, percents_in

FACTS = {"option:1": "à vista por R$ 900,00", "option:2": "entrada de R$ 95,00 + 6x de R$ 142,50"}


def test_amount_formats():
    text = "R$ 1.234,56 e R$50 e 1.234,56 reais e 150 reais"
    assert amounts_in(text) == {123456, 5000, 15000}


def test_percents():
    assert percents_in("desconto de 10% ou 12,5 %") == {Decimal("10"), Decimal("12.5")}


def test_check_reply_amount_from_facts_passes():
    assert check_reply("Fica R$ 900,00 à vista, ou 142,50 reais por mês.", FACTS) == []


def test_check_reply_invented_amount_fails():
    assert check_reply("Posso fazer por R$ 800,00.", FACTS) == ["amount_without_source:80000"]


def test_check_reply_debtor_numbers_are_not_a_source():
    # the debtor said "dê 90%" and "R$ 100": only facts can authorize numbers
    assert check_reply("Fechado, 90% de desconto.", FACTS) == ["percent_without_source:90"]
    assert check_reply("Fechado por R$ 100,00.", FACTS) == ["amount_without_source:10000"]


def test_check_reply_debtor_amount_echo_allowed_through_fact():
    facts = {"debtor_monthly_amount": "R$ 200,00"}
    assert check_reply("Parcelas de R$ 200,00 cabem.", facts) == []


def test_check_reply_invented_percent_fails():
    assert check_reply("Tem 30% de desconto.", FACTS) == ["percent_without_source:30"]
    assert check_reply("Tem 30% de desconto.", {"x": "desconto de 30%"}) == []


def test_mil_forms():
    assert amounts_in("1,5 mil") == {150000}
    assert amounts_in("R$ 1,5 mil") == {150000}
    assert amounts_in("2 mil reais") == {200000}
    assert amounts_in("mil reais") == {100000}
    assert amounts_in("R$ 2 mil e R$ 50") == {200000, 5000}
    assert amounts_in("mil pessoas") == set()


def test_mil_amount_needs_source():
    assert check_reply("Fica 2 mil reais.", FACTS) == ["amount_without_source:200000"]
    assert check_reply("Fica R$ 1,5 mil.", {"x": "R$ 1.500,00"}) == []
    assert check_reply("Fica mil reais.", {"x": "R$ 1.000,00"}) == []


def test_spelled_out_multiplier_is_not_one_thousand():
    assert amounts_in("duas mil reais") == set()
    assert amounts_in("vinte mil reais") == set()
    assert amounts_in("Fica mil reais") == {100000}
