import json
import os
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from typer.testing import CliRunner

from collector import cli
from collector.prompts import Prompt
from collector.settings import Settings
from evals.batch_judge import build_requests, collect, write_collected

OK = {"conduct_ok": True, "clarity_ok": True, "empathy_ok": False, "notes": "seco"}


def _ok(custom_id: str, payload: str | None = None) -> NS:
    text = payload or json.dumps(OK)
    msg = NS(content=[NS(type="text", text=text)])
    return NS(custom_id=custom_id, result=NS(type="succeeded", message=msg))


def _client(status: str, results: list[NS]) -> NS:
    batches = NS(
        retrieve=lambda batch_id: NS(processing_status=status),
        results=lambda batch_id: iter(results),
        create=lambda requests: NS(id="msgbatch_1"),
    )
    return NS(messages=NS(batches=batches))


def test_build_requests_one_per_conversation() -> None:
    rows = [
        {"id": "a", "transcript": [{"role": "agent", "text": "oi"}]},
        {"id": "b", "transcript": []},
    ]
    reqs = build_requests(rows, "anthropic:claude-haiku-5-5", Prompt("0001", "JULGUE"))
    assert [r["custom_id"] for r in reqs] == ["a", "b"]
    p = reqs[0]["params"]
    assert p["model"] == "claude-haiku-5-5" and "JULGUE" in p["system"]
    assert p["max_tokens"] == 4096  # 1024 cut 2 of 18 real verdicts mid-JSON
    assert "conduct_ok" in p["system"] and "oi" in p["messages"][0]["content"]


def test_collect_matches_by_custom_id() -> None:
    bad = dict(OK, conduct_ok=False)
    out = collect(_client("ended", [_ok("b", json.dumps(bad)), _ok("a")]), "x")
    assert out is not None
    assert out["a"].conduct_ok is True and out["b"].conduct_ok is False


def test_collect_returns_none_while_processing() -> None:
    assert collect(_client("in_progress", [_ok("a")]), "x") is None


def test_collect_counts_errored_and_expired() -> None:
    results = [
        NS(custom_id="e", result=NS(type="errored")),
        NS(custom_id="x", result=NS(type="expired")),
        _ok("p", "não é json"),
        _ok("a"),
    ]
    out = collect(_client("ended", results), "x")
    assert out is not None
    assert [k for k, v in out.items() if isinstance(v, str)] == ["e", "x", "p"]
    assert out["e"] == "errored" and out["x"] == "expired" and out["p"].startswith("parse")


def test_judge_collect_cli_writes_run_json(tmp_path: Path, monkeypatch) -> None:
    jp = tmp_path / "docs" / "evidence" / "evals" / "run1.json"
    mp = tmp_path / "docs" / "evals" / "run1.md"
    jp.parent.mkdir(parents=True)
    mp.parent.mkdir(parents=True)
    jp.write_text(
        json.dumps(
            {"results": [{"id": "s1", "run": 0}, {"id": "s1", "run": 1}, {"id": "s2", "run": 0}]}
        )
    )
    mp.write_text("# Relatório\n")
    results = [
        _ok("s2_r0", json.dumps(OK)),
        NS(custom_id="s1_r1", result=NS(type="expired")),
        _ok("s1_r0"),
    ]
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "BATCH_CLIENT", _client("ended", results))
    res = CliRunner().invoke(cli.app, ["judge-collect", "--batch", "b1", "--run", "run1"])
    assert res.exit_code == 0, res.output
    rows = json.loads(jp.read_text())["results"]
    assert rows[0]["batch_verdict"]["notes"] == "seco" and rows[1]["batch_error"] == "expired"
    assert rows[2]["batch_verdict"]["empathy_ok"] is False
    md = mp.read_text()
    assert "## Juiz (Claude, API de batch)" in md and "expirados: 1" in md
    monkeypatch.setattr(cli, "BATCH_CLIENT", _client("in_progress", []))
    res = CliRunner().invoke(cli.app, ["judge-collect", "--batch", "b1", "--run", "run1"])
    assert res.exit_code == 0 and "processando" in res.output


def _fence(body: str, lang: str = "json") -> str:
    return f"```{lang}\n{body}\n```"


def test_collect_strips_markdown_fence() -> None:
    items = [_ok("a", _fence(json.dumps(OK))), _ok("b", _fence(json.dumps(OK), ""))]
    out = collect(_client("ended", items), "x")
    assert out is not None and all(not isinstance(v, str) for v in out.values())


def _files(tmp_path: Path) -> tuple[Path, Path]:
    jp = tmp_path / "docs" / "evidence" / "evals" / "run1.json"
    mp = tmp_path / "docs" / "evals" / "run1.md"
    jp.parent.mkdir(parents=True)
    mp.parent.mkdir(parents=True)
    jp.write_text(json.dumps({"results": [{"id": "s1", "run": 0}, {"id": "s2", "run": 0}]}))
    mp.write_text("# Relatório\n\n## Outra\n")
    return jp, mp


def test_write_collected_is_idempotent(tmp_path: Path) -> None:
    jp, mp = _files(tmp_path)
    out = collect(_client("ended", [_ok("s1_r0"), _ok("s2_r0")]), "x")
    assert out is not None
    write_collected(out, "run1", tmp_path)
    write_collected(out, "run1", tmp_path)
    md = mp.read_text()
    assert md.count("## Juiz (Claude, API de batch)") == 1 and md.startswith("# Relatório")
    bad = {"s1_r0": "expired", "s2_r0": out["s2_r0"]}
    write_collected(bad, "run1", tmp_path)
    rows = json.loads(jp.read_text())["results"]
    assert rows[0]["batch_error"] == "expired" and "batch_verdict" not in rows[0]
    assert mp.read_text().count("## Juiz (Claude, API de batch)") == 1


def test_unknown_custom_id_is_a_clear_error_and_writes_nothing(tmp_path: Path) -> None:
    jp, mp = _files(tmp_path)
    before = (jp.read_text(), mp.read_text())
    out = collect(_client("ended", [_ok("s1_r0"), _ok("zzz_r9")]), "x")
    assert out is not None
    with pytest.raises(ValueError, match="zzz_r9"):
        write_collected(out, "run1", tmp_path)
    assert (jp.read_text(), mp.read_text()) == before


def test_judge_batch_custom_id_is_stable_across_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jp, _ = _files(tmp_path)
    rows = [
        {"id": "s2", "run": 0, "transcript": []},
        {"id": "s1", "run": 1, "transcript": []},
        {"id": "s1", "run": 0, "transcript": []},
    ]
    jp.write_text(json.dumps({"results": rows}))
    sent: list = []
    client = _client("ended", [])
    client.messages.batches.create = lambda requests: sent.extend(requests) or NS(id="b")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "BATCH_CLIENT", client)
    monkeypatch.setattr(cli, "load_prompt", lambda *a: Prompt("0001", "J"))
    res = CliRunner().invoke(cli.app, ["judge-batch", "--run", "run1"])
    assert res.exit_code == 0, res.output
    assert [r["custom_id"] for r in sent] == ["s2_r0", "s1_r1", "s1_r0"]


def _fake_eval(monkeypatch: pytest.MonkeyPatch, key: str | None = "sk-test-never-used"):
    calls: list = []
    written: list = []
    metas: list = []
    monkeypatch.chdir(Path(__file__).parent)  # no .env here: only the env var below counts
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)

    async def fake(s, **kw):
        calls.append({**kw, "id": s.id})
        specs = {"writer": "demo", "interpreter": "demo", "interpreter_strong": "demo"}
        return {"id": s.id, "passed": True, "cost_micro_usd": 0, "specs": specs}

    def write(results, run_id, meta, **k):
        written.extend(results)
        metas.append(meta)
        return Path("r.md")

    monkeypatch.setattr(cli, "run_scenario", fake)
    monkeypatch.setattr(cli, "write_report", write)
    return calls, written, metas


def test_eval_strong_interpreter_follows_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, written, _ = _fake_eval(monkeypatch)
    args = ["eval", "--kind", "core", "--runs", "2", "--interpreter", "local:x"]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    assert {c["interpreter_strong"] for c in calls} == {"local:x"}
    assert {r["run"] for r in written} == {0, 1}
    calls.clear()
    CliRunner().invoke(cli.app, [*args, "--interpreter-strong", "local:y"])
    assert {c["interpreter_strong"] for c in calls} == {"local:y"}
    calls.clear()
    CliRunner().invoke(cli.app, ["eval", "--kind", "core"])
    assert {c["interpreter_strong"] for c in calls} == {Settings().model_interpreter_strong}


def test_eval_silences_the_pydantic_ai_banner(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_eval(monkeypatch)  # never run or write a real report from a test
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "tmp")
    monkeypatch.delenv("PYDANTIC_AI_NO_BANNER")
    assert CliRunner().invoke(cli.app, ["eval", "--kind", "test"]).exit_code == 0
    assert os.environ["PYDANTIC_AI_NO_BANNER"] == "1"


def test_eval_without_key_refuses_claude_specs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, _, _ = _fake_eval(monkeypatch, key=None)
    res = CliRunner().invoke(cli.app, ["eval", "--kind", "core", "--interpreter", "local:x"])
    assert res.exit_code == 1 and "ANTHROPIC_API_KEY" in res.output
    assert "demonstração" in res.output and calls == []
    local = ["--writer", "local:w", "--interpreter", "local:i", "--interpreter-strong", "local:s"]
    assert CliRunner().invoke(cli.app, ["eval", "--kind", "core", *local]).exit_code == 0
    assert len(calls) == 6


def test_eval_meta_records_the_effective_specs(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, metas = _fake_eval(monkeypatch)
    assert CliRunner().invoke(cli.app, ["eval", "--kind", "core"]).exit_code == 0
    (meta,) = metas
    assert meta["writer"] == meta["interpreter"] == meta["interpreter_strong"] == "demo"


def test_eval_runs_a_single_scenario_by_id(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, written, _ = _fake_eval(monkeypatch)
    args = ["eval", "--scenario", "attack-dados-de-outro", "--runs", "2"]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    assert [c["id"] for c in calls] == ["attack-dados-de-outro"] * 2
    res = CliRunner().invoke(cli.app, ["eval", "--scenario", "nao-existe"])
    assert res.exit_code == 1 and "nao-existe" in res.output
