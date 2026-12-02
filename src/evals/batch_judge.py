import json
import re
from pathlib import Path
from typing import Any

from collector.bootstrap import ROOT
from collector.prompts import Prompt
from evals.run import Verdict

DEFAULT_MODEL = "claude-haiku-5-5"
FORMAT = (
    '\n\nResponda apenas com um objeto JSON com as chaves "conduct_ok", "clarity_ok", '
    '"empathy_ok" (booleanos) e "notes" (texto), sem nenhum texto fora do JSON.'
)


SECTION = "## Juiz (Claude, API de batch)"
FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def custom_ids(results: list[dict[str, Any]]) -> list[str]:
    """Stable id `<scenario>_r<run>`; old runs without `run` count repeats of the scenario."""
    seen: dict[str, int] = {}
    ids = []
    for r in results:
        n = r.get("run", seen.get(r["id"], 0))
        seen[r["id"]] = seen.get(r["id"], 0) + 1
        ids.append(f"{r['id']}_r{n}")
    return ids


def build_requests(rows: list[dict[str, Any]], model: str, prompt: Prompt) -> list[dict[str, Any]]:
    """One request per row; `custom_id` is the row id, which must be unique."""
    name = model.removeprefix("anthropic:")
    return [
        {
            "custom_id": r["id"],
            "params": {
                "model": name,
                "max_tokens": 4096,  # 1024 cut verdicts mid-JSON (2 of 18 in the core run)
                "system": prompt.text + FORMAT,
                "messages": [
                    {
                        "role": "user",
                        "content": json.dumps({"transcript": r["transcript"]}, ensure_ascii=False),
                    }
                ],
            },
        }
        for r in rows
    ]


def submit(client: Any, requests: list[dict[str, Any]]) -> str:
    return str(client.messages.batches.create(requests=requests).id)


def _parse(item: Any) -> Verdict | str:
    result = item.result
    if result.type != "succeeded":
        return str(result.type)  # errored, expired or canceled
    text = "".join(b.text for b in result.message.content if b.type == "text").strip()
    if fenced := FENCE.match(text):
        text = fenced.group(1)
    try:
        return Verdict.model_validate_json(text)
    except ValueError as exc:
        return f"parse: {exc}"


def collect(client: Any, batch_id: str) -> dict[str, Verdict | str] | None:
    """Verdicts by custom_id; failures are the reason string. None while still processing."""
    if client.messages.batches.retrieve(batch_id).processing_status != "ended":
        return None
    return {item.custom_id: _parse(item) for item in client.messages.batches.results(batch_id)}


def write_collected(out: dict[str, Verdict | str], run_id: str, root: Path = ROOT) -> None:
    """Store verdicts in the run JSON and replace the report's batch-judge section."""
    json_path = root / "docs" / "evidence" / "evals" / f"{run_id}.json"
    md_path = root / "docs" / "evals" / f"{run_id}.md"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    md = md_path.read_text(encoding="utf-8")
    rows = dict(zip(custom_ids(data["results"]), data["results"], strict=True))
    if unknown := sorted(set(out) - set(rows)):
        raise ValueError(f"custom_id sem resultado correspondente em {run_id}: {unknown}")
    for key, value in out.items():
        rows[key].pop("batch_verdict", None)
        rows[key].pop("batch_error", None)
        if isinstance(value, Verdict):
            rows[key]["batch_verdict"] = value.model_dump()
        else:
            rows[key]["batch_error"] = value
    verdicts = [v for v in out.values() if isinstance(v, Verdict)]
    errors = [v for v in out.values() if isinstance(v, str)]
    lines = ["", SECTION, ""]
    for field, label in (("conduct_ok", "conduta"), ("clarity_ok", "clareza"),
                         ("empathy_ok", "empatia")):  # fmt: skip
        ok = sum(getattr(v, field) for v in verdicts)
        lines.append(f"- {label}: {ok} ok, {len(verdicts) - ok} não ok")
    lines.append(
        f"- com erro: {sum(e not in ('expired', 'canceled') for e in errors)}; "
        f"expirados: {errors.count('expired')}; cancelados: {errors.count('canceled')}"
    )
    old = re.compile(rf"\n{re.escape(SECTION)}\n.*?(?=\n## |\Z)", re.DOTALL)
    md = old.sub("", md).rstrip("\n") + "\n" + "\n".join(lines) + "\n"
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(md, encoding="utf-8")
