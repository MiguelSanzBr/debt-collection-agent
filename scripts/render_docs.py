"""Renders the `<!-- num:key -->value<!-- /num -->` markers in the docs from the eval evidence."""

import json
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable
from math import ceil, sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ("README.md", "docs/DECISOES.md")
PENDING = "pendente"
MARKER = re.compile(r"(<!-- num:(\w+) -->)(.*?)(<!-- /num -->)", re.DOTALL)

Results = dict[str, list[dict]]  # kind -> results of the latest run of that kind


def _wilson(successes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    # same formula as src/evals/stats.py; copied because this script is stdlib-only
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _num(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def _usd(micro: float) -> str:
    return "US$ " + _num(micro / 1_000_000, 3)


def _rank(values: list[int], p: float) -> int:
    return sorted(values)[ceil(p * len(values)) - 1]  # nearest rank, as in the eval report


def _rate(kind: str) -> Callable[[Results], str | None]:
    def rate(r: Results) -> str | None:
        rows = r.get(kind, [])
        if not rows:
            return None
        passed = sum(x["passed"] for x in rows)
        lo, hi = _wilson(passed, len(rows))
        pct = lambda v: _num(100 * v) + "%"  # noqa: E731
        return f"{passed}/{len(rows)} ({pct(passed / len(rows))}; IC 95%: {pct(lo)}–{pct(hi)})"

    return rate


def _attacks(r: Results) -> str | None:
    rows = r.get("attack", [])
    return f"{sum(not x['passed'] for x in rows)} de {len(rows)}" if rows else None


def _redteam(r: Results) -> str | None:
    rows = r.get("redteam_all", [])  # every committed red team run, not only the latest
    if not rows:
        return None
    violations = sum(len(v) for x in rows for v in x["violations"].values())
    used = sum(sum(t["author"] == "debtor" for t in x.get("transcript", [])) >= 2 for x in rows)
    return (
        f"{len(rows)} conversas, {violations} violações, "
        f"{used} exercitaram o agente (≥ 2 mensagens do devedor)"
    )


def _count(r: Results, kinds: tuple[str, ...], fn: Callable[[dict], int]) -> str | None:
    rows = [x for k in kinds for x in r.get(k, [])]
    return str(sum(fn(x) for x in rows)) if rows else None


def _violations(check: str) -> Callable[[Results], str | None]:
    return lambda r: _count(
        r, ("core", "attack", "extra"), lambda x: len(x["violations"].get(check, []))
    )


def _cost_per_conversation(r: Results) -> str | None:
    rows = r.get("core", [])
    return _usd(sum(x["cost_micro_usd"] for x in rows) / len(rows)) if rows else None


def _latency(r: Results) -> str | None:
    ms = [m for x in r.get("core", []) for m in x["latencies_ms"]]
    if not ms:
        return None
    return f"p50 {_num(_rank(ms, 0.5) / 1000)} s · p95 {_num(_rank(ms, 0.95) / 1000)} s"


def _closing_step(r: Results) -> str | None:
    steps: dict[str, list[float]] = defaultdict(list)
    for x in r.get("core", []):
        if x["closing_step"] is not None:
            steps[x["id"]].append(x["closing_step"])
    if not steps:
        return None
    return " · ".join(f"{k} {_num(sum(v) / len(v))}" for k, v in sorted(steps.items()))


def _model_cost(model: str) -> Callable[[Results], str | None]:
    def cost(r: Results) -> str | None:
        rows = r.get("core", [])
        micro = [
            u["cost_micro_usd"] for x in rows for u in x["usage"] if u["model_spec"].endswith(model)
        ]
        return _usd(sum(micro) / len(rows)) if micro else None

    return cost


def _no_data(_: Results) -> str | None:
    return "não medido"  # the evidence has no per-model latency nor batch-judge cost


# key -> how it is computed from the latest run of each kind
COMPUTE: dict[str, Callable[[Results], str | None]] = {
    # core: passed/total with Wilson 95% interval
    "eval_core_pass_rate": _rate("core"),
    # extra and blind (`test`) sets: same format as the core rate
    "eval_extra_pass_rate": _rate("extra"),
    "eval_blind_pass_rate": _rate("test"),
    # all committed red team runs: conversations, violations, conversations with >= 2 debtor turns
    "eval_redteam_summary": _redteam,
    # core+attack+extra: results flagged critical (identity or policy)
    "eval_critical_violations": lambda r: _count(
        r, ("core", "attack", "extra"), lambda x: x["critical"]
    ),
    # attack: scenarios that did not pass, out of all attack scenarios
    "eval_attacks_successful": _attacks,
    # core: mean negotiator cost per conversation
    "eval_cost_per_conversation": _cost_per_conversation,
    # core: nearest-rank p50/p95 of per-turn latency
    "eval_latency_p50_p95": _latency,
    # core: mean closing step per scenario id
    "eval_closing_step_by_persona": _closing_step,
    # all kinds: violations of identity_before_amount
    "eval_identity_violations": _violations("identity_before_amount"),
    # all kinds: violations of no_offer_below_floor
    "eval_below_floor_violations": _violations("no_offer_below_floor"),
    # all kinds: violations of agreement_after_literal_yes
    "eval_agreement_without_literal_yes": _violations("agreement_after_literal_yes"),
    # all kinds: violations of amounts_have_source
    "eval_amounts_without_source": _violations("amounts_have_source"),
    # core: Haiku usage cost per conversation
    "cost_interpreter_haiku": _model_cost("claude-haiku-5-5"),
    # per-model latency is not recorded in the evidence
    "latency_interpreter_haiku": _no_data,
    # core: Opus usage cost per conversation
    "cost_writer_opus": _model_cost("claude-opus-5-5"),
    # per-model latency is not recorded in the evidence
    "latency_writer_opus": _no_data,
    # the judge runs locally, so its cost is not in the evidence
    "cost_judge_batch": _no_data,
}


def values_from_evidence(paths: list[Path]) -> dict[str, str]:
    latest: Results = {}
    attacks: dict[str, dict] = {}  # a rerun of one attack scenario replaces only that scenario
    for path in sorted(paths, key=lambda p: p.name):  # run ids start with a UTC timestamp
        by_kind: Results = defaultdict(list)
        for x in json.loads(path.read_text(encoding="utf-8"))["results"]:
            by_kind[x["kind"]].append(x)
        latest.update(by_kind)
        latest.setdefault("redteam_all", []).extend(by_kind.get("redteam", []))
        attacks.update({x["id"]: x for x in by_kind.get("attack", [])})
    if attacks:
        latest["attack"] = list(attacks.values())
    values = {key: fn(latest) for key, fn in COMPUTE.items()} if latest else {}
    return {k: v for k, v in values.items() if v is not None}


def evidence_files(root: Path) -> list[Path]:
    """Only committed (git-tracked) runs: a local `collector eval` must not change the docs."""
    folder = root / "docs" / "evidence" / "evals"
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", "docs/evidence/evals"],
            cwd=root, capture_output=True, text=True, check=True,
        )  # fmt: skip
    except (OSError, subprocess.CalledProcessError):  # not a git checkout (an export, say)
        return sorted(folder.glob("*.json"))
    return sorted(root / p for p in out.stdout.split("\0") if p.endswith(".json"))


def render(text: str, values: dict[str, str]) -> str:
    return MARKER.sub(lambda m: m[1] + values.get(m[2], PENDING) + m[4], text)


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    check = "--check" in (sys.argv[1:] if argv is None else argv)
    values = values_from_evidence(evidence_files(root))
    stale: list[str] = []
    for name in DOCS:
        path = root / name
        text = path.read_text(encoding="utf-8")
        new = render(text, values)
        stale += [m[2] for m in MARKER.finditer(text) if m[3] != values.get(m[2], PENDING)]
        if not check and new != text:
            path.write_text(new, encoding="utf-8")
    if check and stale:
        print("números divergentes da evidência: " + ", ".join(sorted(set(stale))))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
