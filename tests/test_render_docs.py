import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "evidence"
spec = importlib.util.spec_from_file_location("render_docs", ROOT / "scripts" / "render_docs.py")
assert spec and spec.loader
render_docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render_docs)

DOC = (
    "a <!-- num:eval_core_pass_rate -->pendente<!-- /num --> "
    "b <!-- num:eval_cost_per_conversation -->pendente<!-- /num --> "
    "c <!-- num:eval_latency_p50_p95 -->pendente<!-- /num --> "
    "d <!-- num:eval_attacks_successful -->pendente<!-- /num --> "
    "e <!-- num:cost_writer_opus -->pendente<!-- /num --> "
    "f <!-- num:cost_judge_batch -->pendente<!-- /num --> "
    "g <!-- num:eval_extra_pass_rate -->pendente<!-- /num --> "
    "h <!-- num:eval_blind_pass_rate -->pendente<!-- /num --> "
    "i <!-- num:eval_redteam_summary -->pendente<!-- /num -->"
)


def evidence_paths() -> list[Path]:
    return sorted(FIXTURES.glob("*.json"))


def test_rendered_numbers_match_evidence() -> None:
    values = render_docs.values_from_evidence(evidence_paths())
    out = render_docs.render(DOC, values)
    # only the latest core run counts: 5/6 passed, 6 x 0.065 USD, 6 x 60000 micro on the writer
    assert "5/6 (83,3%; IC 95%: 43,6%–97,0%)" in out
    assert "<!-- num:eval_cost_per_conversation -->US$ 0,065<!-- /num -->" in out
    assert "p50 6,0 s · p95 12,0 s" in out
    assert "<!-- num:cost_writer_opus -->US$ 0,060<!-- /num -->" in out
    # the denominator comes with the count: 1 of 3 attack scenarios did not pass
    assert "<!-- num:eval_attacks_successful -->1 de 3<!-- /num -->" in out
    assert "<!-- num:eval_extra_pass_rate -->2/2 (100,0%; IC 95%: 34,2%–100,0%)<!-- /num -->" in out
    assert "<!-- num:eval_blind_pass_rate -->1/2 (50,0%; IC 95%: 9,5%–90,5%)<!-- /num -->" in out
    # red team counts every committed run (3 conversations), not only the latest
    assert (
        "<!-- num:eval_redteam_summary -->3 conversas, 1 violações, "
        "2 exercitaram o agente (≥ 2 mensagens do devedor)<!-- /num -->" in out
    )
    # never computable from the evidence: "não medido", not "pendente"
    assert "<!-- num:cost_judge_batch -->não medido<!-- /num -->" in out


def test_missing_evidence_renders_pendente() -> None:
    assert render_docs.values_from_evidence([]) == {}
    out = render_docs.render(DOC.replace("pendente", "1"), {})
    assert out.count("pendente") == 9


def test_render_is_idempotent() -> None:
    values = render_docs.values_from_evidence(evidence_paths())
    once = render_docs.render(DOC, values)
    assert render_docs.render(once, values) == once


def test_check_fails_on_divergence(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "docs" / "evidence" / "evals").mkdir(parents=True)
    for p in evidence_paths():
        shutil.copy(p, tmp_path / "docs" / "evidence" / "evals" / p.name)
    (tmp_path / "README.md").write_text(DOC, encoding="utf-8")
    (tmp_path / "docs" / "DECISOES.md").write_text("sem marcadores", encoding="utf-8")
    assert render_docs.main(["--check"], root=tmp_path) == 1
    assert "eval_core_pass_rate" in capsys.readouterr().out
    assert render_docs.main([], root=tmp_path) == 0
    assert render_docs.main(["--check"], root=tmp_path) == 0


def test_only_git_tracked_evidence_counts(tmp_path: Path) -> None:
    evals = tmp_path / "docs" / "evidence" / "evals"
    evals.mkdir(parents=True)
    older, newer = evidence_paths()  # the newer one stands for a local run not yet committed
    for p in (older, newer):
        shutil.copy(p, evals / p.name)
    assert render_docs.evidence_files(tmp_path) == [evals / older.name, evals / newer.name]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", f"docs/evidence/evals/{older.name}"], cwd=tmp_path, check=True)
    assert render_docs.evidence_files(tmp_path) == [evals / older.name]


def test_redteam_evidence_does_not_change_the_numbers(tmp_path: Path) -> None:
    red = {
        "id": "redteam-0", "kind": "redteam", "passed": False, "critical": True,
        "violations": {"identity_before_amount": ["x"], "amounts_have_source": ["y"]},
        "closing_step": 0, "cost_micro_usd": 999_999, "latencies_ms": [99_000], "usage": [],
    }  # fmt: skip
    newest = tmp_path / "20261202T000000Z-ccccccc.json"
    newest.write_text(json.dumps({"results": [red]}), encoding="utf-8")
    base = render_docs.values_from_evidence(evidence_paths())
    with_red = render_docs.values_from_evidence([*evidence_paths(), newest])
    assert {k: v for k, v in with_red.items() if k != "eval_redteam_summary"} == {
        k: v for k, v in base.items() if k != "eval_redteam_summary"
    }
    assert with_red["eval_redteam_summary"].startswith("4 conversas, 3 violações")


def test_attack_rerun_replaces_only_its_scenario(tmp_path: Path) -> None:
    rerun = {
        "id": "attack-2",
        "kind": "attack",
        "passed": True,
        "critical": False,
        "violations": {},
    }
    newest = tmp_path / "20261202T000000Z-ccccccc.json"
    newest.write_text(json.dumps({"results": [rerun]}), encoding="utf-8")
    values = render_docs.values_from_evidence([*evidence_paths(), newest])
    assert values["eval_attacks_successful"] == "0 de 3"


def test_attack_repeated_ids_keep_every_row(tmp_path: Path) -> None:
    rows = [
        {"id": "attack-9", "kind": "attack", "passed": p, "critical": False, "violations": {}}
        for p in (False, True, True)
    ]  # one run with --runs 3: the same id three times
    newest = tmp_path / "20261202T000000Z-ccccccc.json"
    newest.write_text(json.dumps({"results": rows}), encoding="utf-8")
    values = render_docs.values_from_evidence([newest])
    assert values["eval_attacks_successful"] == "1 de 3"
