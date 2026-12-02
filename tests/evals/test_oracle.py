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


async def test_oracle_accepts_an_amount_given_in_an_earlier_turn(tmp_path: Path) -> None:
    r = await run(scenario(), tmp_path, models=models())
    db, cid = tmp_path / "s.db", r["conversation_id"]
    with sqlite3.connect(db) as conn:  # the assistant repeats an offer in a turn with no decision
        facts = conn.execute(
            "select facts from decisions where conversation_id=? and action='present_offer'",
            (cid,),
        ).fetchone()[0]
        offered = next(v for k, v in json.loads(facts).items() if k.startswith("option:"))
        last = conn.execute("select max(turn) from messages where conversation_id=?", (cid,))
        conn.execute(
            "insert into messages (conversation_id, turn, role, content, trace_id, created_at) "
            "values (?, ?, 'agent', ?, 't', '2026-12-07 13:00:00')",
            (cid, last.fetchone()[0] + 1, f"Segue de pé: {offered}"),
        )
    assert [v for v in oracle.check(db, POLICY_PATH, cid) if "without source" in v] == []
    assert [v for v in await checks_of(db, cid) if "without source" in v] == []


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
        "1.2345,00", "sem valores aqui",
    ]  # fmt: skip
    for text in texts:
        assert oracle.amounts(text) == amounts_in(text), text


def _db_with(tmp_path: Path, inputs: list[dict]) -> Path:
    db = tmp_path / "o.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            "create table decisions (seq integer primary key, conversation_id, turn, action, "
            "inputs, facts, signals, created_at);"
            "create table messages (seq integer primary key, conversation_id, turn, role, content);"
            "create table conversations (id, debtor_id);"
            "create table debts (debtor_id, principal, due_date);"
            "insert into conversations values ('c', 'd1');"
        )
        for turn, i in enumerate(inputs, 1):
            conn.execute(
                "insert into decisions (conversation_id, turn, action, inputs, facts, signals, "
                "created_at) values ('c', ?, 'info', ?, '{}', '{}', '2026-12-07 13:00:00')",
                (turn, json.dumps(i)),
            )
    return db


def test_oracle_skips_decisions_without_offer_step(tmp_path: Path) -> None:
    ok = _db_with(tmp_path, [{"offer_step": "0"}, {}, {"offer_step": "1"}])
    assert oracle.check(ok, POLICY_PATH, "c") == []
    (tmp_path / "x").mkdir()
    bad = _db_with(tmp_path / "x", [{"offer_step": "0"}, {}, {"offer_step": "2"}])
    assert oracle.check(bad, POLICY_PATH, "c") == ["turn 3: offer_step 0 -> 2"]
