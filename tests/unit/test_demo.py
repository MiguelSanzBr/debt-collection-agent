import re

import pytest
from structlog.testing import capture_logs

from collector.agent.demo import demo_model
from collector.bootstrap import build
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
    base = Settings(_env_file=None, database_url=url)  # default anthropic specs, no key
    configure_logging()
    with capture_logs() as logs:
        container = await build(base)
    await container.engine.dispose()
    s = container.settings
    assert {s.model_interpreter, s.model_interpreter_strong, s.model_writer} == {"demo"}
    assert [e["event"] for e in logs if e["log_level"] == "warning"] == ["demo_mode_no_api_key"]
