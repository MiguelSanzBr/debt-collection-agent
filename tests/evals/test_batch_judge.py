import json
from pathlib import Path
from types import SimpleNamespace as NS

from typer.testing import CliRunner

from collector import cli
from collector.prompts import Prompt
from evals.batch_judge import build_requests, collect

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
    jp.write_text(json.dumps({"results": [{"id": "s1"}, {"id": "s1"}, {"id": "s2"}]}))
    mp.write_text("# Relatório\n")
    results = [_ok("r2", json.dumps(OK)), NS(custom_id="r1", result=NS(type="expired")), _ok("r0")]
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
