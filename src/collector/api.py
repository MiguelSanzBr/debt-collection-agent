import secrets
import time
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from collector.bootstrap import ROOT, Container, build, reset
from collector.domain.agreements import on_down_payment
from collector.domain.clock import local_today
from collector.domain.engine import option_facts
from collector.domain.models import AuditEvent
from collector.domain.phases import TERMINAL, Phase
from collector.infra.seed import SCENARIO_HINTS
from collector.infra.seed import seed as seed_debtors
from collector.observability.metrics import VOICE_LATENCY
from collector.observability.usage import costs
from collector.settings import Settings
from collector.turn import TurnResult
from collector.voice.speech import to_speech
from collector.voice.voicebox import VoiceFailed, VoiceUnavailable

FRONTEND = ROOT / "frontend"
# shortcut: nenhuma rota tem autenticação; `collector serve` escuta em 127.0.0.1 por padrão.
# Pôr autenticação ou um API gateway antes de expor fora do localhost.
router = APIRouter()
sandbox = APIRouter()


class OpenBody(BaseModel):
    debtor_id: str


class MessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class WebhookBody(BaseModel):
    agreement_id: str


def _c(request: Request) -> Container:
    c: Container = request.app.state.container
    return c


def _spent(usage: Iterable[Any]) -> dict[str, Any]:
    """Cost and tokens of a turn; local models cost 0, so tokens are what measures them."""
    usage = list(usage)
    return {
        "cost_usd": sum(u.cost_micro_usd for u in usage) / 1_000_000,
        "input_tokens": sum(u.input_tokens for u in usage),
        "output_tokens": sum(u.output_tokens for u in usage),
    }


async def _require(c: Container, conversation_id: str) -> None:
    async with c.store_factory() as store:
        if await store.get_conversation(conversation_id) is None:
            raise HTTPException(404, "conversa não encontrada")


@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.post("/conversations", status_code=201)
async def open_conversation(body: OpenBody, request: Request) -> Any:
    opened = await _c(request).turns.open(body.debtor_id)
    if not isinstance(opened, TurnResult):
        return JSONResponse({"reasons": opened}, status_code=409)
    return {
        "conversation_id": opened.conversation_id,
        "reply": opened.reply,
        "phase": opened.phase.name,
        "trace_id": opened.trace_id,
    }


@router.post("/conversations/{conversation_id}/messages")
async def send_message(conversation_id: str, body: MessageBody, request: Request) -> Any:
    c = _c(request)
    await _require(c, conversation_id)
    started = time.perf_counter()
    result = await c.turns.handle(conversation_id, body.text)
    latency_ms = int((time.perf_counter() - started) * 1000)
    async with c.store_factory() as store:
        usage = await store.list_usage(trace_id=result.trace_id)
    return {
        "reply": result.reply,
        "phase": result.phase.name,
        "trace_id": result.trace_id,
        **_spent(usage),
        "latency_ms": latency_ms,
        "decision": result.decision,
    }


MAX_AUDIO_BYTES = 10 * 1024 * 1024
# o Voicebox escolhe o decodificador pela extensão do arquivo
AUDIO_FILES = {
    "audio/webm": "voz.webm", "audio/ogg": "voz.ogg", "audio/mp4": "voz.m4a",
    "audio/wav": "voz.wav", "audio/x-wav": "voz.wav", "audio/mpeg": "voz.mp3",
}  # fmt: skip


@contextmanager
def _voice_errors() -> Iterator[None]:
    try:
        yield
    except VoiceUnavailable as e:
        raise HTTPException(503, str(e)) from e
    except VoiceFailed as e:
        raise HTTPException(502, f"Voicebox: {e}") from e


@sandbox.post("/voice/transcribe")
async def transcribe(request: Request) -> Any:
    """Corpo cru `audio/*` (o que o navegador gravou) → texto da fala do devedor."""
    mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime not in AUDIO_FILES:
        raise HTTPException(415, "envie o áudio como audio/webm, ogg, mp4, wav ou mpeg")
    audio = bytearray()
    async for chunk in request.stream():
        audio += chunk
        if len(audio) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "áudio acima de 10 MB")
    if not audio:
        raise HTTPException(400, "áudio vazio")
    started = time.perf_counter()
    with _voice_errors():
        text = await _c(request).voice.transcribe(bytes(audio), AUDIO_FILES[mime])
    seconds = time.perf_counter() - started
    VOICE_LATENCY.labels("stt").observe(seconds)
    if not text:
        raise HTTPException(422, "Não entendi o áudio. Fale de novo.")
    return {"text": text, "latency_ms": int(seconds * 1000)}


@sandbox.post("/voice/speak")
async def speak(body: MessageBody, request: Request) -> Response:
    """Resposta do agente → WAV; valores, datas e parcelas por extenso, Pix nunca lido."""
    started = time.perf_counter()
    with _voice_errors():
        audio = await _c(request).voice.speak(to_speech(body.text))
    seconds = time.perf_counter() - started
    VOICE_LATENCY.labels("tts").observe(seconds)
    latency = {"X-Latency-Ms": str(int(seconds * 1000))}
    return Response(audio, media_type="audio/wav", headers=latency)


@router.get("/conversations/{conversation_id}/decisions")
async def decisions(conversation_id: str, request: Request) -> Any:
    c = _c(request)
    await _require(c, conversation_id)
    async with c.store_factory() as store:
        rows = await store.list_decisions(conversation_id)
    keys = ("turn", "action", "inputs", "facts", "signals", "interpreter_model", "router_note")
    return [
        {k: getattr(r, k) for k in keys}
        | {"rule_ids": list(r.rule_ids), "explanation": r.explanation, "created_at": r.created_at}
        for r in rows
    ]


@router.get("/conversations/{conversation_id}")
async def conversation(conversation_id: str, request: Request) -> Any:
    async with _c(request).store_factory() as store:
        conv = await store.get_conversation(conversation_id)
        if conv is None:
            raise HTTPException(404, "conversa não encontrada")
        messages = await store.list_messages(conversation_id)
        # a proposta mais recente vem do fato proposal_id da última decisão que propôs
        ids = [d.facts["proposal_id"] for d in await store.list_decisions(conversation_id)
               if "proposal_id" in d.facts]  # fmt: skip
        proposal = await store.get_proposal(ids[-1]) if ids else None
        agreement = await store.agreement_for_proposal(proposal.id) if proposal else None
    return {
        "conversation_id": conv.id,
        "debtor_id": conv.debtor_id,
        "phase": conv.phase.name,
        "messages": [
            {"turn": m.turn, "role": m.role, "content": m.content, "created_at": m.created_at}
            for m in messages
        ],
        "proposal": proposal
        and {
            "id": proposal.id,
            "summary": next(iter(option_facts((proposal.option,)).values())),
            "expires_at": proposal.expires_at,
            "status": proposal.status,
        },
        "agreement": agreement
        and {
            "id": agreement.id,
            "status": agreement.status,
            "pix_code": agreement.pix_code,
            "down_payment_due": agreement.down_payment_due,
        },
    }


# shortcut: webhook sem autenticação nem assinatura (PIX mock), usar HMAC do provedor real
@router.post("/payments/webhook")
async def payment_webhook(body: WebhookBody, request: Request) -> Any:
    c = _c(request)
    async with c.write_store_factory() as store:
        agreement = await store.get_agreement(body.agreement_id)
        if agreement is None:
            raise HTTPException(404, "acordo não encontrado")
        new = on_down_payment(agreement.status)
        if new is None:
            reasons = [f"agreement_{agreement.status}"]
            return JSONResponse({"reasons": reasons}, status_code=409)
        if agreement.status != new:
            proposal = await store.get_proposal(agreement.proposal_id)
            assert proposal is not None
            conv = await store.get_conversation(proposal.conversation_id)
            assert conv is not None
            await store.save_agreement(replace(agreement, status="active"))
            payload = {"agreement_id": agreement.id}
            await store.add_event(
                AuditEvent(conv.id, secrets.token_hex(16), conv.turn, "payment_received",
                           payload, c.clock.now())
            )  # fmt: skip
            await store.commit()
    return {"status": "active"}


@router.get("/observability/costs")
async def observability_costs(
    group_by: Literal["model", "prompt", "conversation", "outcome"], request: Request
) -> Any:
    async with _c(request).store_factory() as store:
        rows = await costs(store, group_by)
    return [{**r, "cost_usd": float(r["cost_usd"])} for r in rows]


@sandbox.get("/debtors")
async def debtors(request: Request) -> Any:
    out = []
    async with _c(request).store_factory() as store:
        for debtor_id, hint in SCENARIO_HINTS.items():
            if d := await store.get_debtor(debtor_id):
                out.append({
                    "id": d.id, "first_name": d.first_name, "hint": hint,
                    "birth_date": d.birth_date, "cpf_prefix": d.cpf_prefix,
                })  # fmt: skip
    return out


@sandbox.post("/debug/seed", status_code=204)
async def debug_seed(request: Request) -> Response:
    c = _c(request)
    # shortcut: o reset abre um segundo engine no mesmo banco (ok no SQLite), trocar no Postgres
    await reset(c.settings)
    async with c.store_factory() as store:
        await seed_debtors(store, local_today(c.clock))
    return Response(status_code=204)


@sandbox.post("/debug/debtors/{debtor_id}/close", status_code=204)
async def debug_close_open(debtor_id: str, request: Request) -> Response:
    """The sandbox "Nova conversa" promises a clean slate; the one-open-conversation-per-debtor
    rule still holds in POST /conversations."""
    c = _c(request)
    async with c.store_factory() as store:
        for conv in await store.list_conversations():
            if conv.debtor_id == debtor_id and conv.phase not in TERMINAL:
                conv.phase, conv.outcome = Phase.CLOSED, "sandbox_reset"
                conv.closed_at = c.clock.now()
                await store.save_conversation(conv)
        await store.commit()
    return Response(status_code=204)


@sandbox.get("/debug/traces")
async def traces(request: Request, limit: int = 20) -> Any:
    c = _c(request)
    async with c.store_factory() as store:
        events = await store.list_events()
        usage = await store.list_usage()
    by_trace: dict[str, list[Any]] = {}
    for u in usage:
        by_trace.setdefault(u.trace_id, []).append(u)
    phase: dict[str, str] = {}
    rows = []
    for e in events:
        if e.kind == "phase_changed":
            phase[e.conversation_id] = e.payload["to"].upper()
        elif e.kind == "turn_completed":
            rows.append({
                "trace_id": e.trace_id, "conversation_id": e.conversation_id, "turn": e.turn,
                "phase": phase.get(e.conversation_id, ""),
                **_spent(by_trace.get(e.trace_id, [])),
                "latency_ms": e.payload["latency_ms"], "created_at": e.created_at,
            })  # fmt: skip
    return rows[::-1][: max(limit, 0)]  # shortcut: lê todos os eventos, paginar no banco se crescer


@sandbox.get("/debug/traces/{trace_id}")
async def trace(trace_id: str, request: Request) -> Any:
    async with _c(request).store_factory() as store:
        events = await store.list_events(trace_id=trace_id)
        usage = await store.list_usage(trace_id=trace_id)
    if not events:
        raise HTTPException(404, "trace não encontrado")
    keys = ("model_spec", "input_tokens", "output_tokens", "cache_read_tokens",
            "cache_write_tokens", "cost_micro_usd")  # fmt: skip
    return {
        "trace_id": trace_id,
        "events": [
            {"kind": e.kind, "payload": e.payload, "created_at": e.created_at} for e in events
        ],
        "usage": [{k: getattr(u, k) for k in keys} for u in usage],
    }


def _wire(app: FastAPI, container: Container) -> None:
    app.state.container = container
    if not container.settings.sandbox_ui_enabled:
        return
    app.include_router(sandbox)

    @app.get("/log", include_in_schema=False)
    async def log_page() -> FileResponse:
        return FileResponse(FRONTEND / "log.html")

    # por último: o mount em "/" esconderia as rotas registradas depois dele
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")


def create_app(container: Container | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        built = await build(Settings())
        _wire(app, built)
        yield
        await built.engine.dispose()

    app = FastAPI(title="collector", lifespan=None if container else lifespan)
    app.include_router(router)
    if container:
        _wire(app, container)
    return app


app = create_app()
