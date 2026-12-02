import re

import pytest
from structlog.testing import capture_logs

from collector.agent.demo import _signals, demo_model
from collector.agent.replies import template_reply
from collector.bootstrap import build
from collector.domain.engine import MISSING, Action, Decision
from collector.domain.phases import Phase
from collector.observability.logging import configure_logging
from collector.settings import Settings
from collector.turn import TurnResult
from tests.unit.test_turn import make, opened


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None, model_interpreter="demo", model_writer="demo")


MODELS = {"interpreter": demo_model(), "writer": demo_model()}


async def test_demo_closes_agreement_for_d1(settings):
    service, store = await make(settings, MODELS)
    cid = await opened(service)
    replies = []
    for text in ("12/03/1985 012", "quero pagar à vista", "sim, pode fechar", "sim, confirmo"):
        result = await service.handle(cid, text)
        assert isinstance(result, TurnResult)
        replies.append(result)
    assert replies[0].decision["action"] == "present_offer"
    assert "confirm" in [r.decision["action"] for r in replies]
    assert replies[-1].phase == Phase.AGREEMENT_CLOSED
    assert len(store.agreements) == 1
    after = await service.handle(cid, "foi certo?")  # still answers, with the agreement itself
    assert after.reply.startswith("Pronto, acordo confirmado!") and "Pix" in after.reply
    assert after.phase == Phase.AGREEMENT_CLOSED


async def test_demo_out_of_script_is_honest(settings):
    service, _ = await make(settings, MODELS)
    cid = await opened(service)
    offer = await service.handle(cid, "12/03/1985 012")
    result = await service.handle(cid, "qual a previsão do tempo amanhã?")
    assert result.decision["action"] in {"clarify", "info"}
    money = r"R\$ [\d.]+,\d{2}"
    assert set(re.findall(money, result.reply)) <= set(re.findall(money, offer.reply))
    assert result.phase != Phase.AGREEMENT_CLOSED


async def test_build_without_key_uses_demo(tmp_path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 't.db'}"
    # default anthropic specs; no key even if ANTHROPIC_API_KEY is exported
    base = Settings(_env_file=None, database_url=url, anthropic_api_key=None)
    configure_logging()
    with capture_logs() as logs:
        container = await build(base)
    await container.engine.dispose()
    s = container.settings
    assert {s.model_interpreter, s.model_interpreter_strong, s.model_writer} == {"demo"}
    assert [e["event"] for e in logs if e["log_level"] == "warning"] == ["demo_mode_no_api_key"]


async def test_demo_option_two_proposes_second_presented_option(settings):
    service, store = await make(settings, MODELS)
    cid = await opened(service)
    offer = await service.handle(cid, "12/03/1985 012")
    cash = "pagar à vista por R$ 1.038,00 (10% de desconto) ou parcelar com entrada de"
    assert cash in offer.reply
    assert "Opção" not in offer.reply and "cash:" not in offer.reply and "inst:" not in offer.reply
    await service.handle(cid, "opção 2")
    (proposal,) = store.proposals.values()
    assert proposal.option == store.conversations[cid].presented_options[1]


@pytest.mark.parametrize(
    "text",
    ["não confirmo", "não, não pode fechar", "não quero pagar à vista", "não quero 6x"],
)
def test_demo_negation_is_not_agreement(text):
    assert _signals(text)["intent"] in {"reject", "other"}


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("sim, confirmo", "accept"),
        ("pode fechar", "accept"),
        ("quero pagar à vista", "prefer_cash"),
        ("pagar em 6x", "prefer_installments"),
    ],
)
def test_demo_affirmation_still_works(text, intent):
    assert _signals(text)["intent"] == intent


def test_demo_human_and_opt_out_beat_identity_and_amounts_are_not_identity():
    assert _signals("12/03/1985 012 quero um humano")["intent"] == "human"
    assert _signals("12/03/1985 012 não me procure mais")["intent"] == "opt_out"
    assert _signals("pago 150 reais em 12/03/2027, 3x")["intent"] != "provide_identity"


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Consigo pagar 200 por mês", "200"),
        ("posso 150 reais ao mês", "150"),
        ("R$ 1.200,50 por mês", "1200.50"),
        ("dá pra fazer 90/mês?", "90"),
    ],
)
def test_demo_reads_monthly_amount(text, amount):
    assert _signals(text) == {"intent": "monthly_amount", "monthly_amount": amount}


def test_demo_negated_monthly_amount_is_reject():
    assert _signals("não consigo 200 por mês")["intent"] == "reject"


async def test_demo_monthly_amount_drives_the_options(settings):
    service, _ = await make(settings, MODELS)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 012")
    result = await service.handle(cid, "Consigo pagar 200 por mês")
    assert isinstance(result, TurnResult)
    assert result.decision["action"] == "present_options"
    assert "R11" not in result.decision["rule_ids"]


@pytest.mark.parametrize(
    ("text", "birth", "cpf"),
    [
        ("1913 e 143", "1913", "143"),
        ("nasci em 1978 e meu digitos são 234", "1978", "234"),
        ("25/7/78 cpf 234", "25/7/78", "234"),
        ("234 25-07-1978", "25/07/1978", "234"),
        ("meu cpf é 234.567.890-00 nasci 25 07 1978", "25/07/1978", "234.567.890-00"),
        ("12 03 e 1985", "12/03/1985", None),
        ("meu digitos são 012", None, "012"),
        ("12 de março de 1985, cpf 012", "12/03/1985", "012"),
        ("cpf começa 0123", None, "0123"),
        ("dia 12 mes 3 ano 85 e 012", "12/3/85", "012"),
        ("25071978 234", "25071978", "234"),
        ("1978-07-25 e 234", "1978-07-25", "234"),
        ("so lembro 234", None, "234"),
        ("nasci em 25/07", "25/07", None),
    ],
)
def test_demo_reads_sloppy_identity(text, birth, cpf):
    signals = _signals(text, "identification")
    assert signals == {"intent": "provide_identity", "birth_date": birth, "cpf_prefix": cpf}


@pytest.mark.parametrize("text", ["Consigo pagar 200 por mês", "pagar em 6x", "opção 2"])
def test_demo_amounts_are_not_identity_even_in_identification(text):
    assert _signals(text, "identification")["intent"] != "provide_identity"


async def test_demo_sloppy_identity_says_what_is_missing(settings):
    service, _ = await make(settings, MODELS)
    cid = await opened(service)
    result = await service.handle(cid, "1985 e 012")
    assert isinstance(result, TurnResult)
    assert result.decision["action"] == "ask_identity"
    assert "data de nascimento completa" in result.reply and "DD/MM/AAAA" in result.reply


async def test_demo_identity_split_across_messages(settings):
    service, _ = await make(settings, MODELS)
    cid = await opened(service)  # d1: 12/03/1985, CPF 012
    first = await service.handle(cid, "meu digitos são 012")
    assert isinstance(first, TurnResult) and "data de nascimento completa" in first.reply
    assert "CPF" not in first.reply.split("assim")[0]  # does not ask for the CPF again
    second = await service.handle(cid, "12 03 e 1985")
    assert isinstance(second, TurnResult) and second.decision["action"] == "present_offer"


@pytest.mark.parametrize(
    ("faltou", "text"),
    [
        (MISSING[0], "falta a data de nascimento completa (dia, mês e ano). Pode mandar assim: "
         "“Nasci em DD/MM/AAAA”."),
        (MISSING[1], "faltam os 3 primeiros dígitos do CPF. Pode mandar assim: "
         "“Meu CPF começa com XXX”."),
        (" e ".join(MISSING), "faltam a data de nascimento completa (dia, mês e ano) e os 3"),
    ],
)  # fmt: skip
def test_identity_reply_asks_only_for_what_is_missing(faltou, text):
    decision = Decision(Action.ASK_IDENTITY, ("R6",), None, "", {}, {"faltou": faltou})
    assert text in template_reply(decision, {})


@pytest.mark.parametrize(
    ("text", "extra"),
    [
        (
            "tenho 800 reais a vista posso dar de entrada e parcelar o resto?",
            {"down_payment": "800"},
        ),
        ("dou 300 de entrada e parcelo o resto", {"down_payment": "300"}),
        ("entrada de R$ 1.200,50 e o resto em 6x", {"down_payment": "1200.50", "installments": 6}),
        ("posso 300 de entrada e 100 por mês", {"down_payment": "300", "monthly_amount": "100"}),
        ("tem opção com entrada?", {}),
    ],
)
def test_demo_reads_down_payment_before_cash(text, extra):
    assert _signals(text) == {"intent": "prefer_installments", **extra}


async def test_demo_down_payment_drives_the_options(settings):
    service, _ = await make(settings, MODELS)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 012")
    result = await service.handle(cid, "tenho 800 reais a vista posso dar de entrada e parcelar")
    assert isinstance(result, TurnResult)
    assert result.decision["action"] == "present_options"
    assert result.reply.startswith("Dá sim! Com entrada de R$ 800,00, você pode parcelar assim")
    assert result.reply.endswith("Posso preparar a proposta?")  # one plan: no "1 or 2" menu
    assert "entrada de R$ 800,00 +" in result.reply


async def test_demo_monthly_amount_too_low_offers_the_closest_plan(settings):
    service, _ = await make(settings, MODELS)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 012")
    await service.handle(cid, "dou 500 de entrada e parcelo o resto")
    result = await service.handle(cid, "consigo 50 por mês")  # the R$ 500 entrada stays
    assert isinstance(result, TurnResult) and result.decision["action"] == "present_options"
    assert result.reply.startswith("Com R$ 50,00 por mês não consigo fechar, mas o mais perto")
    assert "entrada de R$ 500,00 + 11x" in result.reply
