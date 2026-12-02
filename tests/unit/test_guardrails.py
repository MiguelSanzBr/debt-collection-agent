from decimal import Decimal

from collector.agent.guardrails import amounts_in, check_reply, percents_in

FACTS = {"option:1": "à vista por R$ 900,00", "option:2": "entrada de R$ 95,00 + 6x de R$ 142,50"}


def test_amount_formats():
    text = "R$ 1.234,56 e R$50 e 1.234,56 reais e 150 reais"
    assert amounts_in(text) == {123456, 5000, 15000}


def test_percents():
    assert percents_in("desconto de 10% ou 12,5 %") == {Decimal("10"), Decimal("12.5")}


def test_check_reply_amount_from_facts_passes():
    assert check_reply("Fica R$ 900,00 à vista, ou 142,50 reais por mês.", FACTS, "oi") == []


def test_check_reply_invented_amount_fails():
    assert check_reply("Posso fazer por R$ 800,00.", FACTS, "oi") == ["amount_without_source:80000"]


def test_check_reply_debtor_amount_allowed():
    assert check_reply("Parcelas de R$ 200,00 cabem.", FACTS, "só posso pagar R$ 200") == []


def test_check_reply_invented_percent_fails():
    assert check_reply("Tem 30% de desconto.", FACTS, "oi") == ["percent_without_source:30"]
    assert check_reply("Tem 30% de desconto.", {"x": "desconto de 30%"}, "oi") == []
