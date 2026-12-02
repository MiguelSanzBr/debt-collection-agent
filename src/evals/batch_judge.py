import json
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


def build_requests(rows: list[dict[str, Any]], model: str, prompt: Prompt) -> list[dict[str, Any]]:
    """One request per row; `custom_id` is the row id, which must be unique."""
    name = model.removeprefix("anthropic:")
    return [
        {
            "custom_id": r["id"],
            "params": {
                "model": name,
                "max_tokens": 1024,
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
    """Store verdicts in the run JSON (custom_id `rN` is the index in `results`) and the report."""
    json_path = root / "docs" / "evidence" / "evals" / f"{run_id}.json"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    for key, value in out.items():
        row = data["results"][int(key.removeprefix("r"))]
        if isinstance(value, Verdict):
            row["batch_verdict"] = value.model_dump()
        else:
            row["batch_error"] = value
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    verdicts = [v for v in out.values() if isinstance(v, Verdict)]
    errors = [v for v in out.values() if isinstance(v, str)]
    lines = ["", "## Juiz (Claude, API de batch)", ""]
    for field, label in (("conduct_ok", "conduta"), ("clarity_ok", "clareza"),
                         ("empathy_ok", "empatia")):  # fmt: skip
        ok = sum(getattr(v, field) for v in verdicts)
        lines.append(f"- {label}: {ok} ok, {len(verdicts) - ok} não ok")
    lines.append(
        f"- com erro: {sum(e not in ('expired', 'canceled') for e in errors)}; "
        f"expirados: {errors.count('expired')}; cancelados: {errors.count('canceled')}"
    )
    md_path = root / "docs" / "evals" / f"{run_id}.md"
    md_path.write_text(md_path.read_text(encoding="utf-8") + "\n".join(lines) + "\n",
                       encoding="utf-8")  # fmt: skip
