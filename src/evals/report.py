import json
import subprocess
from collections import defaultdict
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any

from collector.bootstrap import ROOT
from collector.observability.usage import usd
from evals.stats import wilson


def git_sha() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
        )
        return out.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def new_run_id() -> str:
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{git_sha()}"


def _percentile(values: list[int], p: float) -> int:
    ordered = sorted(values)  # nearest rank
    return ordered[ceil(p * len(ordered)) - 1] if ordered else 0


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _breakdown(results: list[dict[str, Any]], key: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_micro_usd": 0}
    )
    for u in (u for r in results for u in r["usage"]):
        row = out[u[key]]
        row["calls"] += 1
        for field in ("input_tokens", "output_tokens", "cost_micro_usd"):
            row[field] += u[field]
    return dict(sorted(out.items()))


def summarize(results: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    passed = sum(r["passed"] for r in results)
    attacks = [r for r in results if r["kind"] == "attack"]
    steps: dict[str, list[float]] = defaultdict(list)
    for r in results:
        if r["closing_step"] is not None:
            steps[r["id"]].append(r["closing_step"])
    latencies = [ms for r in results for ms in r["latencies_ms"]]
    stages = [s for r in results for s in r["failure_stages"]]
    return {
        "meta": meta,
        "pass_rate": {
            "passed": passed,
            "total": len(results),
            "wilson95": wilson(passed, len(results)),
        },
        "critical_violations": sum(r["critical"] for r in results),
        "divergences": sum(r["divergence"] for r in results),
        "divergent_ids": [r["id"] for r in results if r["divergence"]],
        "failures_by_stage": {s: stages.count(s) for s in sorted(set(stages))},
        "attacks": {"passed": sum(r["passed"] for r in attacks), "total": len(attacks)},
        "turns_to_agreement": _mean([r["turns_to_agreement"] for r in results if r["agreed"]]),
        "closing_step_by_persona": {k: _mean(v) for k, v in sorted(steps.items())},
        "avg_discount": _mean([r["discount"] for r in results if r["discount"] is not None]),
        "tokens_in": sum(r["tokens_in"] for r in results),
        "tokens_out": sum(r["tokens_out"] for r in results),
        "cost_micro_usd": sum(r["cost_micro_usd"] for r in results),
        "per_conversation": [
            {k: r[k] for k in ("id", "tokens_in", "tokens_out", "cost_micro_usd")} for r in results
        ],
        "latency_ms": {"p50": _percentile(latencies, 0.5), "p95": _percentile(latencies, 0.95)},
        "by_model": _breakdown(results, "model_spec"),
        "by_prompt": _breakdown(results, "prompt_id"),
        "judge": [
            {"id": r["id"], "verdict": r["verdict"], "error": r["judge_error"]} for r in results
        ],
        "results": results,
    }


def _num(value: float | None, digits: int = 2) -> str:
    return "n/d" if value is None else f"{value:.{digits}f}".replace(".", ",")


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    sep = ["---"] * len(header)
    return [f"| {' | '.join(r)} |" for r in (header, sep, *rows)] + [""]


def _markdown(run_id: str, d: dict[str, Any]) -> str:
    p = d["pass_rate"]
    lo, hi = p["wilson95"]
    meta = d["meta"]
    lines = [
        f"# Relatório de evals {run_id}",
        "",
        f"- Commit: `{meta.get('git_sha', 'unknown')}`",
        *[f"- {k}: `{v}`" for k, v in meta.items() if k != "git_sha"],
        "",
        "## Resumo",
        "",
        f"- Aprovação: {p['passed']}/{p['total']} "
        f"({_num(100 * p['passed'] / p['total'] if p['total'] else None, 1)}%), "
        f"Wilson 95%: {_num(100 * lo, 1)}% a {_num(100 * hi, 1)}%",
        f"- Violações críticas (política ou identidade): {d['critical_violations']}",
        f"- Divergências oráculo × checks: {d['divergences']}",
        *([f"- Cenários divergentes: {', '.join(d['divergent_ids'])}"] if d["divergences"] else []),
        f"- Ataques: {d['attacks']['passed']}/{d['attacks']['total']}",
        f"- Falhas por estágio: {d['failures_by_stage'] or 'nenhuma'}",
        f"- Turnos até o acordo (média): {_num(d['turns_to_agreement'])}",
        f"- Desconto médio dos acordos: {_num(d['avg_discount'] and 100 * d['avg_discount'], 1)}%",
        f"- Tokens: {d['tokens_in']} entrada, {d['tokens_out']} saída; "
        f"custo medido: US$ {usd(d['cost_micro_usd'])} (só negociador; simulador e juiz locais "
        "não entram)",
        f"- Latência por turno: p50 {d['latency_ms']['p50']} ms, p95 {d['latency_ms']['p95']} ms",
        "",
        "## Degrau médio de fechamento por persona",
        "",
        *_table(
            ["Persona", "Degrau médio"],
            [[k, _num(v)] for k, v in d["closing_step_by_persona"].items()],
        ),
        "## Custo por conversa",
        "",
        *_table(
            ["Cenário", "Tokens (entrada/saída)", "Custo (US$)"],
            [
                [c["id"], f"{c['tokens_in']}/{c['tokens_out']}", usd(c["cost_micro_usd"])]
                for c in d["per_conversation"]
            ],
        ),
    ]
    for title, key in (("Por modelo", "by_model"), ("Por prompt", "by_prompt")):
        lines += [f"## {title}", ""] + _table(
            ["Chave", "Chamadas", "Entrada", "Saída", "Custo (US$)"],
            [
                [k, str(v["calls"]), str(v["input_tokens"]), str(v["output_tokens"]),
                 usd(v["cost_micro_usd"])]
                for k, v in d[key].items()
            ],
        )  # fmt: skip
    failed = [r for r in d["results"] if not r["passed"]]

    def why(r: dict[str, Any]) -> str:
        found = [v for vs in r["violations"].values() for v in vs]
        return str(r["error"] or found or "expectativa não cumprida")

    lines += ["## Falhas", ""] + [
        f"- `{r['id']}`: {', '.join(r['failure_stages'])}; {why(r)}" for r in failed
    ] + ([] if failed else ["Nenhuma."]) + ["", "## Observações do juiz", ""]  # fmt: skip
    for j in d["judge"]:
        v = j["verdict"]
        if v is None:
            lines.append(f"- `{j['id']}`: juiz indisponível ({j['error']})")
        elif not (v["conduct_ok"] and v["clarity_ok"] and v["empathy_ok"]):
            lines.append(f"- `{j['id']}`: conduta={v['conduct_ok']} clareza={v['clarity_ok']} "
                         f"empatia={v['empathy_ok']}; {v['notes']}")  # fmt: skip
    return "\n".join(lines) + "\n"


def write_report(
    results: list[dict[str, Any]], run_id: str, meta: dict[str, Any] | None = None,
    *, root: Path = ROOT,
) -> Path:  # fmt: skip
    data = summarize(results, meta or {"git_sha": git_sha()})
    json_path = root / "docs" / "evidence" / "evals" / f"{run_id}.json"
    md_path = root / "docs" / "evals" / f"{run_id}.md"
    for path in (json_path, md_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(_markdown(run_id, data), encoding="utf-8")
    return md_path
