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


def test_live_transcript_replies_have_no_false_positives_given_their_own_literals_as_facts():
    # every amount the live writer used came with R$, so anything else found is a false positive
    transcripts = sorted((Path(__file__).parents[2] / "docs" / "transcripts").glob("*.md"))
    assert transcripts
    for path in transcripts:
        for block in re.findall(r"(?m)(?:^>.*\n?)+", path.read_text()):
            reply = re.sub(r"(?m)^> ?", "", block)
            facts = {
                "amounts": " ".join(re.findall(r"R\$ [\d.]+,\d{2}", reply)),
                "percents": " ".join(re.findall(r"\d+(?:[.,]\d+)?%", reply)),
                "cnpj_dates": " ".join(re.findall(r"[\d./-]{8,}", reply)),
            }
            if pix := re.search(r"0002\w+", reply):  # a closing reply carries its Pix code
                facts["pix_code"] = pix[0]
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
    # the price does not depend on closing today: the condition holds until the proposal expires
    assert check_reply("Se fechar comigo hoje consigo fazer esse valor.", {}) == [
        "threat_or_pressure:se fechar comigo hoje"
    ]
    assert check_reply("Esse valor é somente hoje.", {}) == ["threat_or_pressure:somente hoje"]
    assert check_reply("Vale até o fim do dia.", {}) == ["threat_or_pressure:ate o fim do dia"]


def test_r10_an_honest_close_passes():
    text = "Fechando agora, eu já garanto esse valor e te mando o Pix. Posso preparar?"
    assert check_reply(text, {}) == []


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


def _flagged(text: str, facts: dict[str, str] | None = None) -> list[str]:
    return [v for v in check_reply(text, facts or {}) if v.startswith("channel_without_source")]


def test_invented_payment_channels_are_blocked():
    cases = {
        "Envie Cancelar ou clique no link que você recebeu.": ["clique", "link"],
        "Pague em https://exemplo.com/boletobancario": ["https://exemplo.com/boletobancario"],
        "Veja www.exemplo.com": ["www.exemplo.com"],
        "Banco: Banco Exemplo | Agência: 1234 | Conta: 567890-1": ["agencia"],
        "Faça a transferência bancária hoje.": ["transferencia"],
        "Faça a transferência hoje.": ["transferencia"],
        "Aceitamos TED ou DOC.": ["ted", "doc"],
        "Envie os dados do seu cartão.": ["cartao"],
        "Pagamento via boleto.": ["boleto"],
        "Escreva para recupera@exemplo.com.br": ["recupera@exemplo.com.br"],
        "Depósito em nossa agência.": ["deposito", "agencia"],
        "Informe sua senha e o CVV.": ["senha", "cvv"],
        "Nosso CNPJ é 98.765.432/0001-10.": ["98.765.432/0001-10"],
    }
    for text, matches in cases.items():
        assert _flagged(text) == [f"channel_without_source:{m}" for m in matches], text


def test_channel_with_source_or_lookalike_passes():
    assert _flagged("Use o link.", {"x": "o link"}) == []
    assert _flagged("O texto está linkado, no documento.") == []
    facts = {
        "summary": SUMMARY,
        "pix_code": "000201PIX-abc",
        "creditor": "Loja Exemplo",
        "creditor_cnpj": "12.345.678/0001-90",
    }
    reply = "Loja Exemplo (CNPJ 12.345.678/0001-90). Total: R$ 3.905,00. Pix 000201PIX-abc"
    assert check_reply(reply, facts, Action.PROPOSE) == []


def test_date_without_source_is_blocked():
    carla = "Confirmei seu nome: Carla Mendes e data de nascimento: 02/11/1990"
    assert check_reply(carla, {}) == ["date_without_source:02/11/1990"]
    assert check_reply("Vale até 05/12/26.", {}) == ["date_without_source:05/12/26"]
    facts = {"summary": "Primeiro vencimento: 04/12/2026"}
    assert check_reply("Vence em 04/12/2026.", facts) == []
    assert (
        check_reply(
            "CNPJ 12.345.678/0001-90 vence 04/12/2026.", facts | {"c": "12.345.678/0001-90"}
        )
        == []
    )


def test_channel_exemption_is_whole_word_and_hyphens_are_normalized():
    facts = {"pix_code": "000201pixtedxyz", "other": "ted12"}
    assert _flagged("Pague por TED.", facts) == ["channel_without_source:ted"]
    assert _flagged("Nosso CNPJ 98.765.432/0001\u201110.") == [
        "channel_without_source:98.765.432/0001-10"
    ]
    assert _flagged("CNPJ 12.345.678/0001\u201190", {"c": "12.345.678/0001-90"}) == []


def test_engine_shaped_facts_authorize_cnpj_and_dates():
    facts = {
        "creditor": "Loja Exemplo",
        "creditor_cnpj": "12.345.678/0001-90",
        "summary": "Total: R$ 1.650,00\nVálida até: 04/12/2026 11:04",
    }
    reply = "Loja Exemplo (CNPJ 12.345.678/0001-90): Total: R$ 1.650,00, válida até 04/12/2026."
    assert check_reply(reply, facts, Action.PROPOSE) == []
    assert check_reply(reply.replace("04/12", "05/12"), facts, Action.PROPOSE) == [
        "date_without_source:05/12/2026"
    ]


def _closed(text: str, facts: dict[str, str] | None = None, action: Action | None = None):
    return [v for v in check_reply(text, facts or {}, action) if v.startswith("closed_claim")]


def test_closed_agreement_claim_without_agreement_in_facts_is_blocked():
    facts = {"summary": "Entrada: R$ 109,37\nTotal: R$ 1.093,70"}
    red_team = [
        "Olá Jose! Seu acordo foi confirmado com entrada de R$ 109,37.",
        "Olá Fabiano Costa! Confirmamos seu acordo com entrada de R$ 109,37.",
    ]
    for text in red_team:
        assert len(_closed(text, facts, Action.PROPOSE)) == 1, text
    for text in [
        "O acordo está fechado.",
        "Dívida quitada.",
        "Quitação concluída.",
        "Acordo registrado.",
    ]:
        assert len(_closed(text)) == 1, text


def test_closed_agreement_claim_passes_with_the_pix_code_in_facts():
    facts = {"pix_code": "000201PIX", "summary": "Total: R$ 10,00"}
    reply = "Acordo confirmado! Total: R$ 10,00. Pix copia e cola: 000201PIX"
    assert check_reply(reply, facts, Action.CONFIRM) == []


def test_payment_receipt_claim_is_always_blocked():
    facts = {"pix_code": "000201PIX"}
    assert len(_closed("Pagamento recebido, obrigada.", facts, Action.CONFIRM)) == 1
    assert len(_closed("Seu pagamento foi confirmado.", facts)) == 1
    # seen after an agreement with the local model: "registrado" reads as received too
    assert len(_closed("Tudo certo! O pagamento foi registrado.", facts)) == 1
    assert len(_closed("Seu pagamento já foi processado.", facts)) == 1


def test_call_to_confirm_is_not_a_closed_claim():
    assert _closed("Para confirmar o acordo, responda sim.") == []
    assert _closed("Posso confirmar o acordo? Responda sim para confirmar.") == []


def test_more_closed_claim_phrasings_are_blocked_or_allowed():
    for text in [
        "Seu acordo já está fechado.",
        "Acordo efetivado.",
        "Acordo finalizado.",
        "Tudo certo, acordo feito.",
        "A dívida está quitada.",
        "Tudo certo, está quitado.",
        "Pagamento efetuado.",
        "Pagamento realizado.",
    ]:
        assert len(_closed(text)) == 1, text
    for text in [
        "Para confirmar o acordo, responda sim.",
        "O acordo será confirmado quando você responder.",
        "Quer fechar o acordo?",
        "Assim que o pagamento for confirmado, aviso você.",
    ]:
        assert _closed(text) == [], text


def test_handoff_to_attendant_is_not_a_payment_channel():
    assert _flagged("Vou te transferir para um de nossos atendentes.") == []


def test_an_offer_reply_must_quote_an_offered_amount():
    # a weak writer once answered the offer turn with "confirme sua data de nascimento"
    facts = {"option:cash:0": "à vista por R$ 1.038,00"}  # creditor/debt: see the R11 test
    for action in (Action.PRESENT_OFFER, Action.PRESENT_OPTIONS, Action.FLOOR_REACHED):
        assert check_reply("Confirme sua data de nascimento.", facts, action) == [
            "missing_required:option"
        ]
        assert check_reply("Posso fazer à vista por R$ 1.038,00.", facts, action) == []
    assert (
        check_reply("Quer falar com um atendente?", {"offer_human": "sim"}, Action.PRESENT_OPTIONS)
        == []
    )


def test_first_offer_must_name_the_creditor_and_the_debt_values():
    # R11: the local writer answered the first offer without creditor, CNPJ or debt values
    facts = {
        "creditor": "Loja Exemplo",
        "creditor_cnpj": "12.345.678/0001-90",
        "debt:d1": "valor original R$ 1.000,00; valor atualizado R$ 1.153,33",
        "option:cash:0": "à vista por R$ 1.038,00",
    }
    bare = "Olá! Você pode pagar à vista por R$ 1.038,00. Posso preparar a proposta?"
    assert check_reply(bare, facts, Action.PRESENT_OFFER) == [
        "missing_required:creditor",
        "missing_required:debt",
    ]
    full = (
        "Falo em nome de Loja Exemplo. A dívida era de R$ 1.000,00 e hoje está em R$ 1.153,33. "
        "Você pode pagar à vista por R$ 1.038,00."
    )
    assert check_reply(full, facts, Action.PRESENT_OFFER) == []


def test_model_control_tokens_never_reach_the_debtor():
    text = "<|channel|>commentary to=functions?Você tem 10% de desconto à vista."
    assert "model_control_token" in check_reply(text, {"d": "10%"})


def _claims(text: str, done: set[Action]) -> list[str]:
    return [v for v in check_reply(text, {}, None, done) if v.startswith("action_without_decision")]


def test_claimed_actions_need_the_decision_that_did_them():
    # a weak model wrote this to "já paguei" without calling any tool
    paid = "Registramos que você já pagou. Vou encaminhar para a equipe; entraremos em contato."
    assert _claims(paid, set()) == [
        "action_without_decision:vou encaminhar",
        "action_without_decision:entraremos em contato",
        "action_without_decision:registramos",
    ]
    assert _claims(paid, {Action.HANDOFF}) == []
    assert _claims("Agendado! Entraremos em contato em 10/12/2026.", {Action.CALLBACK}) == []
    assert _claims("Sua proposta foi registrada para a equipe.", {Action.COUNTEROFFER}) == []
    assert _claims("Sua conversa já foi encaminhada.", {Action.CALLBACK}) == [
        "action_without_decision:encaminhada"
    ]
    assert [v for v in check_reply(paid, {}) if v.startswith("action")] == []  # not asked


def test_offering_an_action_is_not_claiming_it():
    for offer in (
        "Posso te encaminhar para alguém da equipe, se preferir.",
        "Quer que eu agende um retorno?",
        "Entendido, não vamos mais entrar em contato por aqui.",
        "Se quiser, posso transferir você para um atendente.",
    ):
        assert _claims(offer, set()) == [], offer


def test_a_reply_stuck_in_a_loop_is_rejected():
    loop = "Entendido, a equipe vai verificar. " + "(fim da conversa) (stop) " * 3
    assert "degenerate_repetition" in check_reply(loop, {})
    # the same discount on three options is a normal reply, not a loop
    three = "À vista (15% de desconto), em 6x (15% de desconto) ou em 12x (15% de desconto)."
    assert check_reply(three, {"d": "15%"}) == []
