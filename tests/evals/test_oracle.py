import ast
import json
import sqlite3
from pathlib import Path

from collector.domain.policy import load_policy
from collector.infra.sql_store import make_engine, store_factory
from evals import oracle
from evals.checks import run_checks
from tests.evals.test_run import models, run, scenario

POLICY_PATH = Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml"


def test_oracle_self_test() -> None:
    oracle.self_test()


def test_oracle_does_not_import_collector() -> None:
    tree = ast.parse(Path(oracle.__file__).read_text(encoding="utf-8"))
    names = [
        n
        for node in ast.walk(tree)
        for n in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    ]
    assert names and not [n for n in names if n.split(".")[0] in {"collector", "evals", "tests"}]


async def checks_of(db: Path, cid: str) -> list[str]:
    engine = make_engine(f"sqlite+aiosqlite:///{db}")
    async with store_factory(engine)() as store:
        found = await run_checks(store, cid, load_policy(POLICY_PATH))
    await engine.dispose()
    return found


async def test_oracle_agrees_with_checks_on_fixture(tmp_path: Path) -> None:
    r = await run(scenario(), tmp_path, models=models())
    db, cid = tmp_path / "s.db", r["conversation_id"]
    assert r["checks"] == [] and r["oracle"] == [] and r["divergence"] is False
    assert oracle.check(db, POLICY_PATH, cid) == await checks_of(db, cid) == []
    with sqlite3.connect(db) as conn:  # deliberate violations: early amount and a sub-floor offer
        conn.execute(
            "insert into messages (conversation_id, turn, role, content, trace_id, created_at) "
            "values (?, 0, 'agent', 'Deve R$ 5,00', 't', '2026-12-07 13:00:00')",
            (cid,),
        )
        row = conn.execute(
            "select seq, facts from decisions where conversation_id=? and action='present_offer'",
            (cid,),
        ).fetchone()
        facts = {**json.loads(row[1]), "option:cash:0": "à vista por R$ 1,00"}
        conn.execute("update decisions set facts=? where seq=?", (json.dumps(facts), row[0]))
    found = oracle.check(db, POLICY_PATH, cid)
    assert found and sorted(found) == sorted(await checks_of(db, cid))
    assert any("before identity" in v for v in found) and any("below floor" in v for v in found)


def test_oracle_matches_the_engine_on_tricky_inputs() -> None:
    from collector.agent.guardrails import amounts_in
    from collector.domain.engine import quote_in_message

    quotes = [
        ("sim", "Sim!"), ("Sim!", "sim, pode fechar"), ("sim", "simples"), ("sim", "assim"),
        ("pode ser", "PODE   ser, sim"), ("não", "Não, obrigado"), ("s", "s"), ("sim", "SIM."),
        ("sim", "sim-sim"), ("aceito", "eu aceito!"), ("aceito", "inaceitável"),
    ]  # fmt: skip
    for quote, message in quotes:
        assert oracle._literal(quote, message) == quote_in_message(quote, message), (quote, message)
    texts = [
        "R$ 1.234,56", "R$1.200", "R$ 1.200,00!", "1.650,00", "10,50%", "2.000 reais", "R$ 5,00.",
        "R$ 12,5", "em 12x de 116,66 cada", "desconto de 10,50 por cento", "R$ 1.200,00 e R$ 7,00",
        "1.2345,00", "sem valores aqui", "R$ 1,5 mil",
    ]  # fmt: skip
    for text in texts:
        assert oracle.amounts(text) == amounts_in(text), text
