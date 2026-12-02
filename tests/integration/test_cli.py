import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import click
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from typer.testing import CliRunner

from collector import cli
from collector.settings import Settings
from tests.fakes import FixedClock

ROOT = Path(__file__).parents[2]
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # terça 12:00 em São Paulo
SCRIPT = [
    {"intent": "provide_identity", "birth_date": "12/03/1985", "cpf_prefix": "012"},
    {"intent": "prefer_cash"},
    {"intent": "accept", "confirmation_quote": "sim"},
    {"intent": "accept", "confirmation_quote": "sim, pode fechar"},
]
runner = CliRunner()


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    # fake key: keeps the anthropic specs (no demo relabel); the models below are injected
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-never-used")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("NEGOTIATION_MODE", "pipeline")  # MODELS script the interpreter and writer
    monkeypatch.setattr("collector.bootstrap.SystemClock", lambda: FixedClock(NOW))
    calls = iter(SCRIPT)

    def interpret(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, next(calls))])

    def write(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))  # type: ignore[union-attr]
        facts = json.loads(str(prompt.content))["facts"]
        return ModelResponse(parts=[TextPart(" ".join(facts.values()) or "ok")])

    monkeypatch.setattr(
        cli, "MODELS", {"interpreter": FunctionModel(interpret), "writer": FunctionModel(write)}
    )


def chat(debtor: str, lines: list[str]):
    return runner.invoke(cli.app, ["chat", "--debtor", debtor], input="\n".join(lines) + "\n")


def test_seed_then_chat_closes_deal() -> None:
    assert runner.invoke(cli.app, ["seed"]).exit_code == 0
    result = chat("d1", ["12/03/1985 e 012", "quero à vista", "sim", "sim, pode fechar", "sair"])
    assert result.exit_code == 0, result.output
    assert "br.gov.bcb.pix" in result.output
    assert "fase=agreement_closed" in result.output, result.output
    assert "action=confirm" in result.output and "R19" in result.output
    blocked = chat("d9", [])
    assert blocked.exit_code != 0 and "no_eligible_debt" in blocked.output
    assert runner.invoke(cli.app, ["seed", "--reset"]).exit_code == 0


def test_costs_prints_table() -> None:
    runner.invoke(cli.app, ["seed"])
    chat("d1", ["12/03/1985 e 012", "quero à vista", "sim", "sim, pode fechar"])
    result = runner.invoke(cli.app, ["costs", "--group-by", "model"])
    assert result.exit_code == 0, result.output
    assert "anthropic:claude-haiku-5-5" in result.output
    assert "por acordo" in result.output


def _repo_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("prompts", "policies"):
        shutil.copytree(ROOT / name, tmp_path / name)
    shutil.copy(ROOT / "versions.lock", tmp_path / "versions.lock")
    monkeypatch.chdir(tmp_path)


def test_prompt_check_detects_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo_copy(tmp_path, monkeypatch)
    assert runner.invoke(cli.app, ["prompt", "check"]).exit_code == 0
    edited = tmp_path / "prompts" / "writer" / "0001_initial.md"
    edited.write_text(edited.read_text() + "\nalterado\n")
    result = runner.invoke(cli.app, ["prompt", "check"])
    assert result.exit_code != 0 and "prompts/writer/0001_initial.md" in result.output
    assert runner.invoke(cli.app, ["prompt", "lock"]).exit_code == 0
    assert runner.invoke(cli.app, ["prompt", "check"]).exit_code == 0


def test_prompt_new_copies_latest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo_copy(tmp_path, monkeypatch)
    writer = tmp_path / "prompts" / "writer"
    latest = sorted(writer.glob("0*.md"))[-1]
    before = latest.read_bytes()
    result = runner.invoke(cli.app, ["prompt", "new", "writer", "Tom mais curto"])
    assert result.exit_code == 0, result.output
    current = int(latest.name[:4])
    created = writer / f"{current + 1:04d}_tom_mais_curto.md"
    text = created.read_text()
    assert f'version: "{current + 1:04d}"' in text and f'previous: "{current:04d}"' in text
    assert 'reason: "Tom mais curto"' in text and f'created_at: "{NOW.date()}"' in text
    assert text.split("---\n", 2)[2] == before.decode().split("---\n", 2)[2]
    assert latest.read_bytes() == before
    assert runner.invoke(cli.app, ["prompt", "check"]).exit_code == 0


def test_prompt_new_unknown_name_is_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo_copy(tmp_path, monkeypatch)
    result = runner.invoke(cli.app, ["prompt", "new", "nada", "x"])
    assert result.exit_code == 1 and "nada" in result.output
    assert not isinstance(result.exception, FileNotFoundError)


def test_chat_unknown_debtor_exits_with_reason() -> None:
    result = chat("zzz", [])
    assert result.exit_code != 0 and "debtor_not_found" in result.output


def test_chat_refused_for_open_conversation_hints_seed_reset() -> None:
    runner.invoke(cli.app, ["seed"])
    assert chat("d1", ["sair"]).exit_code == 0  # leaves the conversation open
    again = chat("d1", [])
    assert again.exit_code != 0 and "conversation_already_open" in again.output
    assert "collector seed --reset" in again.output
    assert runner.invoke(cli.app, ["seed", "--reset"]).exit_code == 0


def test_costs_on_empty_db_prints_table() -> None:
    result = runner.invoke(cli.app, ["costs", "--group-by", "outcome"])
    assert result.exit_code == 0 and "custo por acordo" in result.output


def test_seed_twice_is_idempotent() -> None:
    assert runner.invoke(cli.app, ["seed"]).exit_code == 0
    assert runner.invoke(cli.app, ["seed"]).exit_code == 0


def test_seed_uses_the_container_clock() -> None:
    from sqlalchemy import text

    from collector.infra.sql_store import make_engine

    runner.invoke(cli.app, ["seed"])
    import asyncio

    async def due() -> str:
        engine = make_engine(Settings().database_url)
        async with engine.connect() as conn:
            row = await conn.execute(text("select due_date from debts where id='d1-1'"))
            return str(row.scalar_one())

    assert asyncio.run(due()) == str(NOW.date() - timedelta(days=400))


NIGHT = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)  # terça 23:00 em São Paulo


def test_offset_moves_turn_into_contact_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("collector.bootstrap.SystemClock", lambda: FixedClock(NIGHT))
    runner.invoke(cli.app, ["seed"])
    blocked = chat("d1", [])
    assert blocked.exit_code != 0 and "outside_contact_window" in blocked.output
    assert (
        "CLOCK_FIXED" in blocked.output and "CLOCK_OFFSET_HOURS" in blocked.output
    )  # the hint, as for an open conversation
    monkeypatch.setenv("CLOCK_OFFSET_HOURS", "-12")
    assert chat("d1", ["sair"]).exit_code == 0


def test_keyless_demo_with_clock_fixed_ignores_the_real_clock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # sem .env: nenhuma chave real, o modo demo é o de verdade
    sunday = datetime(2026, 12, 6, 23, 0, tzinfo=UTC)  # domingo 20:00 em São Paulo
    monkeypatch.setattr("collector.bootstrap.SystemClock", lambda: FixedClock(sunday))
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(cli, "MODELS", None)
    runner.invoke(cli.app, ["seed"])
    assert chat("d1", []).exit_code != 0  # domingo: R3 recusa
    monkeypatch.setenv("CLOCK_FIXED", "2026-12-07T10:00:00-03:00")  # segunda 10h
    steps = ["12/03/1985 012", "quero pagar à vista", "sim, pode fechar", "sim, confirmo"]
    result = chat("d1", steps)
    assert result.exit_code == 0, result.output
    assert "demo_mode_no_api_key" in result.output
    assert "fase=agreement_closed" in result.output, result.output


def test_eval_command_is_importable_by_the_installed_cli(tmp_path: Path) -> None:
    code = "import evals.run, evals.report, evals.checks"
    proc = subprocess.run(  # -I: no PYTHONPATH and no cwd, only what the install provides
        [sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr
    result = runner.invoke(cli.app, ["eval", "--help"])
    # CI forces color (GITHUB_ACTIONS), and rich splits the option name with ANSI codes
    assert result.exit_code == 0 and "--concurrency" in click.unstyle(result.output)


def test_eval_with_no_scenarios_writes_no_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "load_scenarios", lambda kind=None: [])
    result = runner.invoke(cli.app, ["eval", "--kind", "test"])
    assert result.exit_code == 0 and "nenhum relatório" in result.output


def test_every_command_silences_the_pydantic_ai_banner(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "tmp")
    monkeypatch.delenv("PYDANTIC_AI_NO_BANNER")
    assert runner.invoke(cli.app, ["costs"]).exit_code == 0
    assert os.environ["PYDANTIC_AI_NO_BANNER"] == "1"


def test_a_scenario_that_raises_does_not_abort_the_eval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from evals.run import _blank
    from evals.scenario import load_scenarios

    three = load_scenarios("core")[:3]
    monkeypatch.setattr(cli, "load_scenarios", lambda kind=None: three)

    async def fake(s, **kw):  # type: ignore[no-untyped-def]
        if s.id == three[0].id:
            raise RuntimeError("banco caiu")
        return {**_blank(s), "passed": True, "specs": {"writer": "w"}}

    saved: list[dict] = []
    monkeypatch.setattr(cli, "run_scenario", fake)
    monkeypatch.setattr(
        cli, "write_report", lambda results, run_id, meta: saved.extend(results) or tmp_path
    )
    result = runner.invoke(cli.app, ["eval", "--kind", "core"])
    assert result.exit_code == 0, result.output
    assert "2/3 cenários aprovados" in result.output
    bad = next(r for r in saved if r["id"] == three[0].id)
    assert bad["passed"] is False and bad["error"] == "RuntimeError: banco caiu"
    assert bad["failure_stages"] == ["flow"] and bad["run"] == 0
