import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import AsyncEngine

from collector.api import create_app
from collector.bootstrap import build
from collector.infra.seed import seed
from collector.settings import Settings
from tests.fakes import FixedClock

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # terça 12:00 em São Paulo
SCRIPT = [
    {"intent": "provide_identity", "birth_date": "12/03/1985", "cpf_prefix": "012"},
    {"intent": "prefer_cash"},
    {"intent": "accept", "confirmation_quote": "sim"},
    {"intent": "accept", "confirmation_quote": "sim, pode fechar"},
]


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setattr("collector.bootstrap.SystemClock", lambda: FixedClock(NOW))


async def make_client(engines: list[AsyncEngine], script: list[dict] = SCRIPT) -> httpx.AsyncClient:
    calls = iter(script)

    def interpret(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, next(calls))])

    def write(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))  # type: ignore[union-attr]
        facts = json.loads(str(prompt.content))["facts"]
        return ModelResponse(parts=[TextPart(" ".join(facts.values()) or "ok")])

    models = {"interpreter": FunctionModel(interpret), "writer": FunctionModel(write)}
    # the scripted models are the interpreter and the writer: the pipeline flow
    container = await build(Settings(negotiation_mode="pipeline"), models)
    engines.append(container.engine)
    async with container.store_factory() as store:
        await seed(store, NOW.date())
    transport = httpx.ASGITransport(app=create_app(container))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    engines: list[AsyncEngine] = []
    async with await make_client(engines) as c:
        yield c
    await engines[0].dispose()


@pytest.fixture
async def sandbox(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("SANDBOX_UI_ENABLED", "true")
    engines: list[AsyncEngine] = []
    async with await make_client(engines) as c:
        yield c
    await engines[0].dispose()


async def open_d1(client: httpx.AsyncClient) -> dict:
    r = await client.post("/conversations", json={"debtor_id": "d1"})
    assert r.status_code == 201
    return r.json()


async def say(client: httpx.AsyncClient, cid: str, text: str) -> dict:
    r = await client.post(f"/conversations/{cid}/messages", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


async def close_deal(client: httpx.AsyncClient) -> str:
    cid = (await open_d1(client))["conversation_id"]
    for text in ("12/03/1985 e 012", "à vista", "sim", "sim, pode fechar"):
        last = await say(client, cid, text)
    assert last["phase"] == "AGREEMENT_CLOSED"
    return cid


async def test_open_and_message_return_phase_and_trace(client) -> None:
    opened = await open_d1(client)
    assert set(opened) == {"conversation_id", "reply", "phase", "trace_id"}
    assert opened["phase"] == "IDENTIFICATION" and opened["trace_id"]
    data = await say(client, opened["conversation_id"], "12/03/1985 e 012")
    assert set(data) == {
        "reply", "phase", "trace_id", "cost_usd", "input_tokens", "output_tokens", "latency_ms",
        "decision",
    }  # fmt: skip
    assert data["phase"] == "NEGOTIATION"
    assert isinstance(data["cost_usd"], float) and data["latency_ms"] >= 0
    assert data["input_tokens"] > 0 and data["output_tokens"] > 0  # local models cost 0
    assert set(data["decision"]) == {"action", "rule_ids", "explanation"}


async def test_open_blocked_is_409_with_reasons(client) -> None:
    r = await client.post("/conversations", json={"debtor_id": "d9"})
    assert r.status_code == 409
    assert "no_eligible_debt" in r.json()["reasons"]


async def test_message_validation(client) -> None:
    cid = (await open_d1(client))["conversation_id"]
    for text in ("", "x" * 2001):
        r = await client.post(f"/conversations/{cid}/messages", json={"text": text})
        assert r.status_code == 422


async def test_unknown_conversation_is_404(client) -> None:
    for method, path in [
        ("POST", "/conversations/nope/messages"),
        ("GET", "/conversations/nope"),
        ("GET", "/conversations/nope/decisions"),
    ]:
        r = await client.request(method, path, json={"text": "oi"} if method == "POST" else None)
        assert r.status_code == 404, path


async def payment_events(client: httpx.AsyncClient, cid: str) -> int:
    container = client._transport.app.state.container  # type: ignore[attr-defined]
    async with container.store_factory() as store:
        events = await store.list_events(conversation_id=cid)
    return sum(e.kind == "payment_received" for e in events)


async def test_webhook_rejects_broken_agreement(client) -> None:
    cid = await close_deal(client)
    agreement = (await client.get(f"/conversations/{cid}")).json()["agreement"]
    container = client._transport.app.state.container  # type: ignore[attr-defined]
    async with container.store_factory() as store:
        stored = await store.get_agreement(agreement["id"])
        stored.status = "broken"
        await store.save_agreement(stored)
        await store.commit()
    r = await client.post("/payments/webhook", json={"agreement_id": agreement["id"]})
    assert r.status_code == 409 and r.json() == {"reasons": ["agreement_broken"]}
    after = (await client.get(f"/conversations/{cid}")).json()["agreement"]
    assert after["status"] == "broken" and await payment_events(client, cid) == 0


async def test_r20_payment_webhook_activates_agreement(client) -> None:
    cid = await close_deal(client)
    agreement = (await client.get(f"/conversations/{cid}")).json()["agreement"]
    assert agreement["status"] == "awaiting_down_payment" and agreement["pix_code"]
    r = await client.post("/payments/webhook", json={"agreement_id": agreement["id"]})
    assert r.status_code == 200 and r.json() == {"status": "active"}
    after = (await client.get(f"/conversations/{cid}")).json()["agreement"]
    assert after["status"] == "active"
    await client.post("/payments/webhook", json={"agreement_id": agreement["id"]})
    assert await payment_events(client, cid) == 1
    assert (await client.post("/payments/webhook", json={"agreement_id": "x"})).status_code == 404


async def test_conversation_detail_has_messages_and_proposal(client) -> None:
    cid = (await open_d1(client))["conversation_id"]
    for text in ("12/03/1985 e 012", "à vista", "sim"):
        await say(client, cid, text)
    detail = (await client.get(f"/conversations/{cid}")).json()
    assert detail["debtor_id"] == "d1" and detail["agreement"] is None
    assert [m["role"] for m in detail["messages"]][:2] == ["agent", "debtor"]
    assert set(detail["messages"][0]) == {"turn", "role", "content", "created_at"}
    assert set(detail["proposal"]) == {"id", "summary", "expires_at", "status"}
    assert detail["proposal"]["status"] == "open"


async def test_costs_endpoint(client) -> None:
    await close_deal(client)
    r = await client.get("/observability/costs", params={"group_by": "model"})
    rows = r.json()
    assert r.status_code == 200 and rows
    assert set(rows[0]) == {"key", "calls", "input_tokens", "output_tokens", "cost_usd"}
    assert isinstance(rows[0]["cost_usd"], float)
    assert (await client.get("/observability/costs", params={"group_by": "x"})).status_code == 422


async def test_decisions_endpoint_lists_every_turn(client) -> None:
    cid = await close_deal(client)
    rows = (await client.get(f"/conversations/{cid}/decisions")).json()
    assert [r["turn"] for r in rows] == [1, 2, 3, 4]
    assert set(rows[0]) == {
        "turn", "action", "rule_ids", "explanation", "inputs", "facts", "signals",
        "interpreter_model", "router_note", "created_at",
    }  # fmt: skip
    assert rows[-1]["action"] == "confirm" and "R19" in rows[-1]["rule_ids"]


async def test_debug_trace_returns_events_and_usage(sandbox) -> None:
    cid = (await open_d1(sandbox))["conversation_id"]
    data = await say(sandbox, cid, "12/03/1985 e 012")
    r = await sandbox.get(f"/debug/traces/{data['trace_id']}")
    body = r.json()
    assert body["trace_id"] == data["trace_id"]
    assert {"phase_changed", "turn_completed"} <= {e["kind"] for e in body["events"]}
    assert set(body["events"][0]) == {"kind", "payload", "created_at"}
    assert body["usage"] and "cost_micro_usd" in body["usage"][0]
    listed = (await sandbox.get("/debug/traces", params={"limit": 20})).json()
    assert listed[0]["trace_id"] == data["trace_id"]  # most recent first
    assert listed[0]["phase"] == "NEGOTIATION" and listed[0]["turn"] == 1
    assert listed[0]["cost_usd"] == data["cost_usd"] and listed[0]["latency_ms"] >= 0
    assert listed[0]["input_tokens"] == data["input_tokens"]
    assert listed[0]["output_tokens"] == data["output_tokens"]
    assert (await sandbox.get("/debug/traces/nope")).status_code == 404


async def test_sandbox_routes_hidden_by_default(client) -> None:
    for method, path in [
        ("GET", "/"), ("GET", "/log"), ("GET", "/debtors"), ("POST", "/debug/seed"),
        ("GET", "/debug/traces"), ("GET", "/debug/traces/x"), ("GET", "/app.mjs"),
        ("POST", "/voice/transcribe"), ("POST", "/voice/speak"),
        ("POST", "/debug/debtors/d1/close"),
    ]:  # fmt: skip
        assert (await client.request(method, path)).status_code == 404, path


async def test_sandbox_serves_frontend_when_enabled(sandbox) -> None:
    assert "<html" in (await sandbox.get("/")).text.lower()
    assert "<html" in (await sandbox.get("/log")).text.lower()
    assert (await sandbox.get("/app.mjs")).status_code == 200
    debtors = (await sandbox.get("/debtors")).json()
    d1 = next(d for d in debtors if d["id"] == "d1")
    assert d1 == {
        "id": "d1", "first_name": "Ana", "hint": "coopera, paga à vista",
        "birth_date": "1985-03-12", "cpf_prefix": "012",
    }  # fmt: skip
    cid = (await open_d1(sandbox))["conversation_id"]
    assert (await sandbox.post("/debug/seed")).status_code == 204
    assert (await sandbox.get(f"/conversations/{cid}")).status_code == 404
    assert len((await sandbox.get("/debtors")).json()) == 10


async def test_sandbox_new_conversation_closes_the_open_one_first(sandbox) -> None:
    # a conversa aberta pode ser de outra aba ou de antes do reload: o chat não a vê na lista
    cid = (await open_d1(sandbox))["conversation_id"]
    assert (await sandbox.post("/conversations", json={"debtor_id": "d1"})).status_code == 409
    assert (await sandbox.post("/debug/debtors/d1/close")).status_code == 204
    closed = (await sandbox.get(f"/conversations/{cid}")).json()
    assert closed["phase"] == "CLOSED"
    assert (await open_d1(sandbox))["conversation_id"] != cid


async def test_one_active_conversation_and_one_agreement_per_debtor() -> None:
    engines: list[AsyncEngine] = []
    async with await make_client(engines, SCRIPT[:3] * 2 + SCRIPT[3:] * 2) as client:
        a = (await open_d1(client))["conversation_id"]
        r = await client.post("/conversations", json={"debtor_id": "d1"})
        assert r.status_code == 409 and r.json() == {"reasons": ["conversation_already_open"]}
        container = client._transport.app.state.container  # type: ignore[attr-defined]
        async with container.engine.begin() as conn:  # a database from before the unique index
            await conn.execute(sql("DROP INDEX uq_conversations_active_debtor"))
        async with container.write_store_factory() as store:  # one left from before the guard
            await store.save_conversation(replace(await store.get_conversation(a), id="b"))
            await store.commit()
        for cid in (a, "b"):
            for text in ("12/03/1985 e 012", "à vista", "sim"):
                await say(client, cid, text)
        first, second = [await say(client, cid, "sim, pode fechar") for cid in (a, "b")]
        assert first["phase"] == "AGREEMENT_CLOSED"
        assert second["phase"] == "HUMAN_HANDOFF" and second["decision"]["rule_ids"] == ["R5"]
        details = [(await client.get(f"/conversations/{cid}")).json() for cid in (a, "b")]
        assert details[0]["agreement"] and details[1]["agreement"] is None
    await engines[0].dispose()


class FailingPayment:
    async def create_charge(self, *args: object) -> str:
        raise RuntimeError("gateway Pix fora do ar")


async def test_failure_after_the_llm_hands_off_and_keeps_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("collector.bootstrap.MockPayment", FailingPayment)
    engines: list[AsyncEngine] = []
    async with await make_client(engines) as client:
        cid = (await open_d1(client))["conversation_id"]
        for text in ("12/03/1985 e 012", "à vista", "sim"):
            await say(client, cid, text)
        last = await say(client, cid, "sim, pode fechar")  # 200, not 500
        assert last["phase"] == "HUMAN_HANDOFF" and last["decision"]["rule_ids"] == ["R25"]
        detail = (await client.get(f"/conversations/{cid}")).json()
        assert detail["messages"][-2]["content"] == "sim, pode fechar"
        assert detail["agreement"] is None and detail["proposal"]["status"] == "rejected"
        container = client._transport.app.state.container  # type: ignore[attr-defined]
        async with container.store_factory() as store:
            assert await store.list_usage(trace_id=last["trace_id"])
    await engines[0].dispose()
