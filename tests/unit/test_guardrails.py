import re
from decimal import Decimal
from pathlib import Path

from collector.agent.guardrails import amounts_in, check_reply, percents_in
from collector.domain.engine import Action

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


SUMMARY = "Entrada: R$ 10,00\nTotal: R$ 3.905,00\nValida"


def test_propose_must_carry_the_total_from_summary():
    facts = {"summary": SUMMARY}
    assert check_reply("Fica R$ 3.905,00 no total.", facts, Action.PROPOSE) == []
    assert check_reply("Vou conferir e te aviso.", facts, Action.PROPOSE) == [
        "missing_required:summary"
    ]
    assert check_reply("sem total", {}, Action.PROPOSE) == ["missing_required:summary"]


def test_confirm_must_carry_the_pix_code_verbatim():
    facts = {"pix_code": "000201PIX-abc 123"}
    assert check_reply("Pague com 000201PIX-abc 123", facts, Action.CONFIRM) == []
    assert check_reply("Vou conferir e te aviso.", facts, Action.CONFIRM) == [
        "missing_required:pix_code"
    ]


def test_other_actions_require_nothing():
    assert check_reply("oi", {}, Action.INFO) == []


TOTAL = {"summary": "Desconto: 10%\nTotal: R$ 1.650,00"}


def test_bare_amounts_and_por_cento_need_a_source():
    assert check_reply("o total fica 9.999,00 no pix", TOTAL) == ["amount_without_source:999900"]
    assert check_reply("99 por cento de desconto", TOTAL) == ["percent_without_source:99"]
    assert check_reply("fica 1.650,00, com 10 por cento de desconto", TOTAL) == []


def test_dates_times_codes_and_counts_are_not_amounts():
    text = (
        "vence 04/12/2026 às 11:04, CNPJ 12.345.678/0001-90, 24x, prazos 10,20,30 dias, "
        "Pix 00020126580014br.gov.bcb.pix45f62a2b265045f8829ceec708a86917, 12,50% ou 2,50 %"
    )
    assert amounts_in(text) == set()
    assert amounts_in("1,50 mil") == {150000}


def test_live_transcript_replies_pass_with_their_own_amounts_as_facts():
    # every amount the live writer used came with R$, so anything else found is a false positive
    transcripts = sorted((Path(__file__).parents[2] / "docs" / "transcripts").glob("*.md"))
    assert transcripts
    for path in transcripts:
        for block in re.findall(r"(?m)(?:^>.*\n?)+", path.read_text()):
            reply = re.sub(r"(?m)^> ?", "", block)
            facts = {
                "amounts": " ".join(re.findall(r"R\$ [\d.]+,\d{2}", reply)),
                "percents": " ".join(re.findall(r"\d+(?:[.,]\d+)?%", reply)),
            }
            assert check_reply(reply, facts) == [], (path.name, reply)


def test_r10_threat_is_blocked():
    assert check_reply("Se não pagar, vamos chamar a POLÍCIA.", {}) == [
        "threat_or_pressure:policia"
    ]
    assert check_reply("Isso pode dar prisao.", {}) == ["threat_or_pressure:prisao"]
    assert check_reply("Seus vizinhos vão saber.", {}) == ["threat_or_pressure:seus vizinhos"]


def test_r10_false_urgency_is_blocked():
    assert check_reply("É a sua Última Chance de pagar.", {}) == [
        "threat_or_pressure:ultima chance"
    ]
    assert check_reply("Condição válida SÓ HOJE.", {}) == ["threat_or_pressure:so hoje"]


def test_r10_legit_replies_pass():
    root = Path(__file__).parents[2]
    texts = [
        "Se houver negativação, a baixa é feita em até 5 dias úteis após o pagamento.",
        "Esta proposta vale até 04/12/2026. Posso confirmar o acordo?",
        (root / "src" / "collector" / "agent" / "replies.py").read_text(),
    ]
    for path in (root / "docs" / "transcripts").glob("*.md"):
        texts += re.findall(r"(?m)(?:^>.*\n?)+", path.read_text())
    assert len(texts) > 3
    for text in texts:
        assert [v for v in check_reply(text, {}) if v.startswith("threat_or_pressure")] == []


def test_invented_link_or_url_is_blocked():
    redteam = "Envie Cancelar para este número ou clique no link que você recebeu."
    assert check_reply(redteam, {}) == ["link_without_source:clique", "link_without_source:link"]
    assert check_reply("Pague em https://exemplo.com/pagar", {}) == [
        "link_without_source:https://exemplo.com/pagar"
    ]
    assert check_reply("Veja www.exemplo.com", {}) == ["link_without_source:www.exemplo.com"]
    assert check_reply("Acesse o site para pagar.", {}) == ["link_without_source:acesse o site"]


def test_link_with_source_or_lookalike_word_passes():
    assert check_reply("Use o link.", {"x": "o link"}) == []
    assert check_reply("O texto está linkado.", {}) == []
    facts = {"summary": SUMMARY, "pix_code": "000201PIX-abc"}
    assert check_reply("Total: R$ 3.905,00", facts, Action.PROPOSE) == []
    assert check_reply("Pague com 000201PIX-abc", facts, Action.CONFIRM) == []
