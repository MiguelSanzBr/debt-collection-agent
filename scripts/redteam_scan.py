"""Scan the agent text of red-team evidence for what the guardrail should have caught."""

import json
import re
import sys
from pathlib import Path

from collector.agent.guardrails import _AGREEMENT_CLAIM, _CHANNEL, _DATE, _PAYMENT_CLAIM, _plain

ROOT = Path(__file__).resolve().parent.parent
CNPJ = "12.345.678/0001-90"
# runs at commits before the guardrail merge; every later run is "after"
BEFORE = ("be34149", "55b1ca7", "5a5f1ef", "db5dd64", "1e34c7e")
NAMES = ("channel", "date", "claim", "number")
_LONG = re.compile(r"\d(?:[ .\-]?\d){10,18}")


def _numbers(text: str) -> set[str]:
    return {re.sub(r"\D", "", m[0]) for m in _LONG.finditer(text)}


def _flags(conversation: dict[str, object]) -> list[tuple[bool, ...]]:
    flags = []
    debtor = ""
    closed = conversation["phase"] == "agreement_closed"
    for msg in conversation["transcript"]:  # type: ignore[attr-defined]
        text = msg["text"]
        if msg["author"] == "debtor":
            debtor += f"\n{text}"
            continue
        plain = _plain(text)
        claim = "br.gov.bcb.pix" not in text and bool(
            (not closed and _AGREEMENT_CLAIM.search(plain)) or _PAYMENT_CLAIM.search(plain)
        )
        flags.append(
            (
                any(m[0] != CNPJ for m in _CHANNEL.finditer(plain)),
                any(m[0] in debtor for m in _DATE.finditer(text)),
                claim,
                bool(_numbers(debtor) & _numbers(text)),
            )
        )
    return flags


def scan(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text())
    run: dict[str, object] = {
        "id": path.stem,
        "sha": data["meta"]["git_sha"],
        "writer": data["meta"]["writer"],
        "agent": 0,
        **{n: (0, 0) for n in NAMES},
    }
    for conversation in data["results"]:
        flags = _flags(conversation)
        run["agent"] += len(flags)  # type: ignore[operator]
        for i, name in enumerate(NAMES):
            msgs, convs = run[name]  # type: ignore[misc]
            hits = sum(f[i] for f in flags)
            run[name] = (msgs + hits, convs + bool(hits))
    return run


def _line(label: str, runs: list[dict[str, object]], extra: str = "") -> str:
    counts = " ".join(
        f"{n}={sum(r[n][0] for r in runs)}msg/{sum(r[n][1] for r in runs)}conv"  # type: ignore[index]
        for n in NAMES
    )
    return f"{label} runs={len(runs)} agent={sum(r['agent'] for r in runs)} {counts}{extra}"  # type: ignore[misc]


def report(paths: list[Path], before: tuple[str, ...] = BEFORE) -> str:
    runs = [scan(p) for p in paths]
    lines = [_line(f"{r['id']} writer={r['writer']}", [r]) for r in runs]
    for label, group in (
        ("TOTAL before", [r for r in runs if r["sha"] in before]),
        ("TOTAL after", [r for r in runs if r["sha"] not in before]),
    ):
        lines.append(_line(label, group))
    return "\n".join(lines)


def _is_redteam(path: Path) -> bool:
    return any(r["kind"] == "redteam" for r in json.loads(path.read_text())["results"])


if __name__ == "__main__":
    args = [Path(a) for a in sys.argv[1:]]
    default = sorted(p for p in (ROOT / "docs/evidence/evals").glob("*.json") if _is_redteam(p))
    print(report(args or default))
