import asyncio
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Literal

import typer
import uvicorn
from pydantic_ai.models import Model

from alembic import command
from collector.bootstrap import ROOT, build
from collector.bootstrap import reset as reset_db
from collector.domain.clock import local_today
from collector.infra.migrations import alembic_config
from collector.infra.seed import seed as seed_debtors
from collector.observability.usage import cost_per_agreement, costs, usd
from collector.prompts import load_prompt
from collector.settings import Settings
from collector.turn import TurnResult
from collector.versioning import main as versioning_main
from collector.versioning import resolve
from evals.batch_judge import (
    DEFAULT_MODEL,
    build_requests,
    collect,
    custom_ids,
    submit,
    write_collected,
)
from evals.report import git_sha, new_run_id, write_report
from evals.run import _blank, run_scenario
from evals.scenario import Scenario, load_scenarios

app = typer.Typer(no_args_is_help=True)
prompt_app = typer.Typer(no_args_is_help=True)
app.add_typer(prompt_app, name="prompt")

# hook de teste: modelos injetados no lugar dos reais (chaves "interpreter" e "writer")
MODELS: dict[str, Model] | None = None
# hook de teste: cliente falso da API de batch
BATCH_CLIENT: Any = None


@app.callback()
def main() -> None:
    """Agente de cobrança: dados, conversa, API, custos e evals."""
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")  # every command, chat and serve included


@app.command()
def seed(reset: bool = typer.Option(False, help="Apaga as tabelas antes (só dev).")) -> None:
    """Cria os devedores de exemplo d1 a d10."""

    async def run() -> None:
        settings = Settings()
        if reset:
            await reset_db(settings)
        c = await build(settings, MODELS)
        async with c.store_factory() as store:
            await seed_debtors(store, local_today(c.clock))

    asyncio.run(run())
    typer.echo("Devedores d1 a d10 criados.")


@app.command()
def chat(debtor: str = typer.Option(..., "--debtor", help="Id do devedor, ex.: d1.")) -> None:
    """Conversa no terminal; termine com 'sair' ou EOF."""

    async def run() -> int:
        c = await build(Settings(), MODELS)
        opened = await c.turns.open(debtor)
        if not isinstance(opened, TurnResult):
            typer.echo(f"Conversa bloqueada: {', '.join(opened)}", err=True)
            if "conversation_already_open" in opened:
                typer.echo("Em dev, rode `collector seed --reset` para recomeçar.", err=True)
            if "outside_contact_window" in opened:
                typer.echo(
                    "Em dev, `CLOCK_FIXED=<ISO>` ou `CLOCK_OFFSET_HOURS=-12` leva o relógio "
                    "para a janela.",
                    err=True,
                )
            return 1
        typer.echo(opened.reply)
        # shortcut: leitura bloqueante do stdin no laço async, ok com um usuário;
        # trocar por leitura async se virar servidor
        for line in sys.stdin:
            text = line.strip()
            if text == "sair":
                break
            if not text:
                continue
            result = await c.turns.handle(opened.conversation_id, text)
            async with c.store_factory() as store:
                micro = sum(
                    u.cost_micro_usd for u in await store.list_usage(trace_id=result.trace_id)
                )
            d = result.decision
            typer.echo(result.reply)
            typer.echo(
                f"[fase={result.phase.value} custo_usd={usd(micro)} action={d['action']} "
                f"rule_ids={','.join(d['rule_ids'])} explicação={d['explanation']}]"
            )
        return 0

    raise typer.Exit(asyncio.run(run()))


@app.command()
def migrate() -> None:
    """Aplica as migrações do banco (alembic upgrade head)."""
    command.upgrade(alembic_config(), "head")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Endereço de escuta."),
    port: int = typer.Option(8000, help="Porta."),
) -> None:
    """Sobe a API HTTP."""
    uvicorn.run("collector.api:app", host=host, port=port)


@app.command("costs")
def costs_cmd(
    group_by: Literal["model", "prompt", "conversation", "outcome"] = typer.Option(
        "model", "--group-by"
    ),
) -> None:
    """Tabela de custo por grupo e custo médio por acordo."""

    async def run() -> None:
        c = await build(Settings(), MODELS)
        async with c.store_factory() as store:
            rows = await costs(store, group_by)
            per_agreement = await cost_per_agreement(store)
        typer.echo(f"{group_by}\tchamadas\ttokens_in\ttokens_out\tcusto_usd")
        for r in rows:
            typer.echo(
                f"{r['key']}\t{r['calls']}\t{r['input_tokens']}\t{r['output_tokens']}\t{r['cost_usd']}"
            )
        typer.echo(f"custo por acordo (USD): {per_agreement}")

    asyncio.run(run())


@app.command("eval")
def eval_cmd(
    kind: Literal["core", "extra", "attack", "test", "redteam"] = typer.Option("core", "--kind"),
    runs: int = typer.Option(1, "--runs", min=1, help="Repetições de cada cenário."),
    writer: str | None = typer.Option(None, help="Modelo do redator (padrão: Settings)."),
    interpreter: str | None = typer.Option(None, help="Modelo do intérprete (padrão: Settings)."),
    interpreter_strong: str | None = typer.Option(
        None, "--interpreter-strong", help="Intérprete forte (padrão: o --interpreter, se dado)."
    ),
    simulator: str | None = typer.Option(
        None,
        help="Modelo do devedor simulado. Para personas fiéis, use anthropic:claude-haiku-5-5.",
    ),
    judge: str | None = typer.Option(None, help="Modelo do juiz."),
    concurrency: int = typer.Option(3, "--concurrency", min=1, help="Cenários em paralelo."),
    scenario: str | None = typer.Option(
        None, "--scenario", help="Roda só o cenário com este id (ignora --kind)."
    ),
) -> None:
    """Roda os cenários contra o agente com um devedor simulado e grava o relatório."""
    s = Settings()
    specs = {
        "writer": writer or s.model_writer,
        "interpreter": interpreter or s.model_interpreter,
        # com --interpreter local, o padrão não pode escalar para o Opus pago
        "interpreter_strong": interpreter_strong or interpreter or s.model_interpreter_strong,
        "simulator": simulator or s.model_debtor_simulator,
        "judge": judge or s.model_judge,
    }
    agent = ("writer", "interpreter", "interpreter_strong")
    if not s.anthropic_api_key and any(specs[k].startswith("anthropic:") for k in agent):
        typer.echo(
            "Sem ANTHROPIC_API_KEY o agente cairia no modo demonstração e o relatório mediria o "
            "roteiro, não o Claude. Defina a chave no .env ou passe modelos locais em --writer, "
            "--interpreter e --interpreter-strong.",
            err=True,
        )
        raise typer.Exit(1)
    everything = load_scenarios() + load_scenarios("redteam")
    base = [s for s in everything if s.id == scenario] if scenario else load_scenarios(kind)
    if scenario and not base:
        typer.echo(f"Cenário '{scenario}' não existe.", err=True)
        raise typer.Exit(1)
    scenarios = base * runs
    if not scenarios:
        typer.echo(f"Nenhum cenário do tipo '{kind}'; nada a rodar e nenhum relatório gravado.")
        raise typer.Exit(0)

    async def run() -> list[dict[str, Any]]:
        gate = asyncio.Semaphore(concurrency)
        # shortcut: um SQLite temporário por execução, descartado ao fim; guardar se for auditar
        with tempfile.TemporaryDirectory() as tmp:

            async def one(n: int, sc: Scenario) -> dict[str, Any]:
                async with gate:
                    url = f"sqlite+aiosqlite:///{tmp}/{n}.db"
                    try:
                        result = await run_scenario(sc, db_url=url, models=MODELS, **specs)
                    except Exception as exc:  # noqa: BLE001 - one scenario never aborts the run
                        err = {"error": f"{type(exc).__name__}: {exc}", "failure_stages": ["flow"]}
                        result = {**_blank(sc), **err}
                    return {**result, "run": n // len(base)}

            return list(await asyncio.gather(*(one(n, sc) for n, sc in enumerate(scenarios))))

    results = asyncio.run(run())
    run_id = new_run_id()
    # the agent specs as build() left them, not as requested
    path = write_report(
        results,
        run_id,
        {"git_sha": git_sha(), **specs, **next((r["specs"] for r in results if r["specs"]), {})},
    )
    micro = sum(r["cost_micro_usd"] for r in results)
    typer.echo(f"{sum(r['passed'] for r in results)}/{len(results)} cenários aprovados")
    typer.echo(f"custo medido (USD): {usd(micro)}")
    typer.echo(f"relatório: {path}")


@prompt_app.command("new")
def prompt_new(name: str, reason: str) -> None:
    """Copia a última versão publicada do prompt para a próxima, sem editar a antiga."""
    try:
        latest = resolve(Path("prompts") / name)
    except FileNotFoundError:
        typer.echo(f"Prompt '{name}' não existe em prompts/.", err=True)
        raise typer.Exit(1) from None
    today = local_today(asyncio.run(build(Settings())).clock)
    number = f"{int(latest.name[:4]) + 1:04d}"
    slug = unicodedata.normalize("NFKD", reason).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_")[:40]
    body = latest.read_text().split("---\n", 2)[2]
    header = {
        "version": number,
        "previous": latest.name[:4],
        "created_at": today.isoformat(),
        "reason": reason,
    }
    lines = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in header.items())
    target = latest.with_name(f"{number}_{slug}.md")
    target.write_text(f"---\n{lines}---\n{body}")
    typer.echo(f"Criado {target}; rode `collector prompt lock` ao publicar.")


@prompt_app.command("check")
def prompt_check() -> None:
    """Falha se algum arquivo publicado difere de versions.lock."""
    raise typer.Exit(versioning_main(["check"]))


@prompt_app.command("lock")
def prompt_lock() -> None:
    """Regrava versions.lock com os arquivos atuais."""
    raise typer.Exit(versioning_main(["lock"]))


def _batch_client() -> Any:
    if BATCH_CLIENT is not None:
        return BATCH_CLIENT
    from anthropic import Anthropic

    key = Settings().anthropic_api_key
    return Anthropic(api_key=key.get_secret_value() if key else None)


def _run_json(run: str) -> Path:
    return ROOT / "docs" / "evidence" / "evals" / f"{run}.json"


@app.command("judge-batch")
def judge_batch(
    run: str = typer.Option(..., "--run", help="Id da execução de eval."),
    model: str = typer.Option(
        DEFAULT_MODEL, "--model", help="Modelo Claude (anthropic: opcional)."
    ),
) -> None:
    """Envia as conversas de uma execução ao juiz pela API de batch."""
    results = json.loads(_run_json(run).read_text(encoding="utf-8"))["results"]
    rows = [
        {"id": c, "transcript": r["transcript"]}
        for c, r in zip(custom_ids(results), results, strict=True)
    ]
    prompt = load_prompt("judge", ROOT / "prompts")
    typer.echo(f"batch: {submit(_batch_client(), build_requests(rows, model, prompt))}")


@app.command("judge-collect")
def judge_collect(
    batch: str = typer.Option(..., "--batch", help="Id do batch."),
    run: str = typer.Option(..., "--run", help="Id da execução de eval."),
) -> None:
    """Grava no relatório da execução os vereditos do batch, se já terminou."""
    out = collect(_batch_client(), batch)
    if out is None:
        typer.echo("Batch ainda processando.")
        raise typer.Exit(0)
    try:
        write_collected(out, run, ROOT)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    typer.echo(f"{len(out)} resultados gravados em {run}")
