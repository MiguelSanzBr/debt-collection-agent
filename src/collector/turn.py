import asyncio
import secrets
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import structlog
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from sqlalchemy.exc import IntegrityError

from collector.agent.guardrails import check_reply
from collector.agent.interpreter import InterpretError, InterpretResult, interpret
from collector.agent.negotiator import negotiate, tidy
from collector.agent.replies import template_reply
from collector.agent.writer import HISTORY_BUDGET_TOKENS, WriteResult, write_reply
from collector.application.actions import TurnContext, apply, build_state
from collector.domain.clock import Clock, local_now
from collector.domain.eligibility import opening_reasons
from collector.domain.engine import Action, Decision, debt_facts, decide, option_facts
from collector.domain.models import AuditEvent, Conversation, Message, UsageRow
from collector.domain.offers import summary
from collector.domain.phases import PAUSED, TERMINAL, Phase, Trigger, transition
from collector.domain.policy import Policy
from collector.domain.ports import PaymentPort, Store
from collector.domain.signals import Intent, Signals
from collector.llm import route
from collector.observability import metrics
from collector.observability.redaction import hmac_id
from collector.observability.tracing import tracer
from collector.observability.usage import usage_rows
from collector.prompts import load_prompt
from collector.settings import Settings

FIXED_TEXT = frozenset(
    {Action.ASK_IDENTITY, Action.IDENTITY_FAILED, Action.IDENTITY_LOCKED, Action.PROPOSE}
)
SAFE_REPLY = (
    "Desculpe, tive um problema para montar a resposta. Vou te passar para uma pessoa da equipe."
)
REDACTED = "[dados de identificação omitidos]"
CONVERSING = frozenset({Phase.IDENTIFICATION, Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION})
# after the agreement the assistant keeps answering about it (the engine decides nothing more);
# handed off or with a callback, it answers too, and the debtor may resume negotiating (R29)
TALKING = CONVERSING | {Phase.AGREEMENT_CLOSED} | PAUSED
CONVERSE = {"action": "converse", "rule_ids": [], "explanation": "conversa sem decisão do motor"}
CLOSED_REPLY = "Esta conversa foi encerrada. Se precisar de algo mais, entre em contato conosco."
CLOSED_REPLIES = {  # after the end, a fixed reply that fits how it ended (pipeline: no LLM)
    Phase.HUMAN_HANDOFF: "Sua conversa está com a nossa equipe, e em breve você recebe um retorno "
    "por aqui.",
    Phase.AGREEMENT_CLOSED: "Seu acordo já está fechado. Se precisar de algo mais, entre em "
    "contato conosco.",
}
# what was already done when the turn began: the assistant may say so ("já foi encaminhada")
DONE_BEFORE = {
    Phase.HUMAN_HANDOFF: Action.HANDOFF,
    Phase.CALLBACK_SCHEDULED: Action.CALLBACK,
    Phase.AGREEMENT_CLOSED: Action.CONFIRM,
}
log = structlog.get_logger(__name__)


def identity_verified(conv: Conversation) -> bool:
    # proxy: options are only presented after identification, and never cleared afterwards
    return not (
        conv.phase == Phase.IDENTIFICATION
        or (conv.phase in TERMINAL and not conv.presented_options)
    )


@dataclass(frozen=True)
class TurnResult:
    conversation_id: str
    reply: str
    phase: Phase
    trace_id: str
    decision: dict[str, Any]


def _summary(decision: Decision) -> dict[str, Any]:
    return {
        "action": decision.action.value,
        "rule_ids": list(decision.rule_ids),
        "explanation": decision.explanation,
    }


def _r25(reason: str, phase: Phase) -> Decision:
    return Decision(
        Action.HANDOFF,
        ("R25",),
        Trigger.HUMAN_REQUESTED,
        f"R25: {reason}; transfere para um atendente",
        {"phase": phase.value, "reason": reason},
        {},
    )


class TurnService:
    def __init__(
        self,
        store_factory: Callable[[], AbstractAsyncContextManager[Store]],
        clock: Clock,
        payment: PaymentPort,
        policy: Policy,
        settings: Settings,
        targets: dict[str, Any],
        prompt_root: Path,
        agent_name: str = "Ana",
        models: dict[str, Model] | None = None,
    ) -> None:
        self.store_factory = store_factory
        self.clock = clock
        self.payment = payment
        self.policy = policy
        self.settings = settings
        self.runtime = targets["runtime"]
        self.prompt_root = prompt_root
        self.agent_name = agent_name
        self.models = models or {}
        # shortcut: lock em memória (1 processo) e o dict nunca encolhe; trocar por lock no banco
        # e limpar locks de conversas encerradas se escalar
        self._locks: dict[str, asyncio.Lock] = {}

    async def open(self, debtor_id: str) -> TurnResult | list[str]:
        async with self.store_factory() as store:
            try:
                result = await self._open(store, debtor_id)
                if isinstance(result, TurnResult):
                    await store.commit()
                return result
            except IntegrityError:  # the unique index caught a racing open of the same debtor
                await store.rollback()
                return ["conversation_already_open"]
            except BaseException:
                await store.rollback()
                raise

    async def _open(self, store: Store, debtor_id: str) -> TurnResult | list[str]:
        debtor = await store.get_debtor(debtor_id)
        if debtor is None:
            return ["debtor_not_found"]
        now = local_now(self.clock)
        due_dates = [d.due_date for d in await store.list_debts(debtor_id) if d.status == "open"]
        reasons = opening_reasons(due_dates, debtor.opted_out, now, self.policy)
        if debtor.locked_until and debtor.locked_until > now:
            reasons.append("verification_locked")
        # shortcut: reads every conversation, filter by debtor in the store if it grows
        convs = await store.list_conversations()
        if any(c.debtor_id == debtor_id and c.phase not in TERMINAL for c in convs):
            reasons.append("conversation_already_open")
        if reasons:
            return reasons
        prompt = load_prompt(
            "opening",
            self.prompt_root,
            agent_name=self.agent_name,
            debtor_first_name=debtor.first_name,
        )
        trace_id = secrets.token_hex(16)
        phase = transition(Phase.OPENING, Trigger.OPENED)
        conv = Conversation(uuid4().hex, debtor_id, phase, 0, 0, 0, 0, (), False, None, now, None)
        await store.save_conversation(conv)
        await store.add_message(Message(conv.id, 0, "agent", prompt.text, trace_id, now, None))
        payload = {"from": Phase.OPENING.value, "to": phase.value}
        await store.add_event(AuditEvent(conv.id, trace_id, 0, "phase_changed", payload, now))
        decision = {
            "action": "OPEN",
            "rule_ids": ["R5", "R6"],
            "explanation": "R5/R6: dívida elegível e dentro da janela de contato; abre a conversa",
        }
        return TurnResult(conv.id, prompt.text, phase, trace_id, decision)

    async def handle(self, conversation_id: str, text: str) -> TurnResult:
        key = self.settings.hmac_key.get_secret_value().encode()
        with tracer().start_as_current_span("turn") as span:
            span.set_attribute("conversation.id", hmac_id(key, conversation_id))
            span.set_attribute("policy.version", self.policy.version)
            ids = self._ids()  # resolved once per turn
            span.set_attribute("prompt.id", list(ids))
            started = time.perf_counter()
            result = await self._handle_locked(conversation_id, text, ids)
            metrics.LATENCY.observe(time.perf_counter() - started)
            metrics.TURNS.labels(result.phase.value, result.decision["action"]).inc()
            span.set_attribute("conversation.phase", result.phase.value)
            span.set_attribute("decision.action", result.decision["action"])
            span.set_attribute("decision.rule_ids", result.decision["rule_ids"])
            return result

    async def _handle_locked(
        self, conversation_id: str, text: str, ids: tuple[str, str]
    ) -> TurnResult:
        lock = self._locks.setdefault(conversation_id, asyncio.Lock())
        async with lock, self.store_factory() as store:
            try:
                result = await self._handle(store, conversation_id, text, ids)
                await store.commit()
                return result
            except BaseException:
                await store.rollback()
                raise

    async def _context(self, store: Store, conv: Conversation) -> str:
        lines = [
            f"Opção {i}: {v}"
            for i, v in enumerate(option_facts(conv.presented_options).values(), 1)
        ]
        if proposal := await store.open_proposal(conv.id):
            option = next(iter(option_facts((proposal.option,)).values()))
            lines.append(
                f"proposta aberta: {option}; primeiro vencimento {proposal.first_due:%d/%m/%Y}"
            )
        decisions = await store.list_decisions(conv.id)
        if decisions:
            lines += [
                f"{k}: sim" for k in ("offer_human", "offer_callback") if k in decisions[-1].facts
            ]
        return "\n".join(lines)

    def _ids(self) -> tuple[str, str]:
        s = self.settings
        interp = load_prompt("interpreter", self.prompt_root, s.prompt_interpreter_version)
        writ = load_prompt("writer", self.prompt_root, s.prompt_writer_version)
        return interp.id, writ.id

    async def _handle(
        self, store: Store, conversation_id: str, text: str, ids: tuple[str, str]
    ) -> TurnResult:
        started = time.perf_counter()
        conv = await store.get_conversation(conversation_id)
        if conv is None:
            raise KeyError(conversation_id)
        trace_id = secrets.token_hex(16)
        now, rt, settings = self.clock.now(), self.runtime, self.settings
        stored = text if identity_verified(conv) else REDACTED  # R9
        if conv.phase in TERMINAL and not await self._talks_after_close(store, conv):
            # no LLM; kept so a human sees it (an opt-out, say)
            await store.add_message(
                Message(conv.id, conv.turn, "debtor", stored, trace_id, now, None)
            )
            closed = {"phase": conv.phase.value}
            await store.add_event(
                AuditEvent(conv.id, trace_id, conv.turn, "message_after_close", closed, now)
            )
            fixed = {"action": "closed", "rule_ids": [], "explanation": "conversa já encerrada"}
            reply = CLOSED_REPLIES.get(conv.phase, CLOSED_REPLY)
            return TurnResult(conv.id, reply, conv.phase, trace_id, fixed)
        debtor = await store.get_debtor(conv.debtor_id)
        assert debtor is not None
        history = await store.list_messages(conv.id)
        conv.turn += 1
        interp_id, writer_id = ids
        timeout = rt["turn_timeout_s"]

        spent = sum(u.cost_micro_usd for u in await store.list_usage(conversation_id=conv.id))
        cap = round(rt["max_cost_usd_per_conversation"] * 1_000_000)
        result: InterpretResult | None = None
        interp_sink: list[ModelMessage] = []
        writer_sink: list[ModelMessage] = []
        attempts = [settings.model_interpreter, settings.model_interpreter_strong]
        if conv.turn > rt["max_turns_per_conversation"]:
            decision = _r25("limite de turnos por conversa atingido", conv.phase)
        elif spent >= cap:
            decision = _r25("limite de custo por conversa atingido", conv.phase)
        elif settings.negotiation_mode == "agent" and conv.phase in TALKING:
            return await self._negotiate(store, conv, debtor, text, stored, trace_id, history)
        else:
            try:
                async with asyncio.timeout(timeout):
                    result = await interpret(
                        text, conv.phase, await self._context(store, conv), settings,
                        prompt_root=self.prompt_root, model=self.models.get("interpreter"),
                        sink=interp_sink,
                    )  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - any provider failure hands off
                if isinstance(exc, InterpretError) and exc.attempts:
                    attempts = exc.attempts
                decision = _r25(f"falha do intérprete ({type(exc).__name__})", conv.phase)
        signals = result.signals if result else Signals(intent=Intent.OTHER)
        open_proposal = await store.open_proposal(conv.id)
        ctx = TurnContext(
            store, self.clock, self.payment, self.policy, conv, debtor, open_proposal, trace_id,
            writer_id, signals, result.model_spec if result else "",
            result.note if result else decision.explanation,
        )  # fmt: skip
        before = replace(conv), replace(debtor)
        try:
            if result:
                today = local_now(self.clock).date()
                debts = await store.list_debts(debtor.id)
                state = build_state(conv, debtor, debts, open_proposal, self.policy, today, text)
                decision = decide(state, signals, self.policy, now)
            extra = await apply(decision, ctx)
        except Exception as exc:  # noqa: BLE001 - a failed decision hands off like a failed read
            log.exception("decision_failed", trace_id=trace_id, conversation_id=conv.id)
            await store.rollback()  # drops what apply wrote before failing; nothing else is lost
            conv, debtor = ctx.conversation, ctx.debtor = replace(before[0]), replace(before[1])
            decision = _r25(f"falha ao decidir ({type(exc).__name__})", conv.phase)
            if result:  # the template replies, as for a failed read
                attempts, result = result.attempts, None
            extra = await apply(decision, ctx)
        await store.add_message(Message(conv.id, conv.turn, "debtor", stored, trace_id, now, None))

        write: WriteResult | None = None
        # fixed text, like the opening: the identity request says exactly what is missing (R6/R7)
        # and the proposal carries the whole summary (R18); a weak writer cut both
        fixed_text = decision.action in FIXED_TEXT
        if result and not fixed_text:
            attempts = result.attempts
            try:
                async with asyncio.timeout(timeout):
                    write = await write_reply(
                        decision, extra, history, text, settings,
                        prompt_root=self.prompt_root, model=self.models.get("writer"),
                        sink=writer_sink,
                        history_budget_tokens=rt.get(
                            "history_budget_tokens", HISTORY_BUDGET_TOKENS
                        ),
                    )  # fmt: skip
            except Exception:  # noqa: BLE001 - the template is the safe fallback
                write = None
        facts = {**decision.facts, **extra}
        reply = write.text if write else ""
        violations = (
            [] if fixed_text else check_reply(reply, facts, decision.action, {decision.action})
        )
        if not write or violations:
            try:
                reply = template_reply(decision, extra)
                template_bad = check_reply(reply, facts, decision.action)
            except Exception as exc:  # noqa: BLE001 - never leave the debtor without a reply
                template_bad = [f"template_error:{type(exc).__name__}"]
            if template_bad:
                reply = SAFE_REPLY
            violations += template_bad
        rows = self._usage(
            interp_sink, trace_id, conv, now, "interpreter", attempts[-1], interp_id, attempts
        )
        rows += self._usage(
            writer_sink, trace_id, conv, now, "writer", route("writer", settings).spec, writer_id
        )
        return await self._finish(
            store, conv, trace_id, started, reply, violations, rows, _summary(decision),
            handoff=decision.action == Action.HANDOFF, before_phase=before[0].phase,
        )  # fmt: skip

    def _usage(
        self,
        msgs: list[ModelMessage],
        trace_id: str,
        conv: Conversation,
        now: Any,
        component: str,
        spec: str,
        prompt: str,
        specs: list[str] | None = None,
    ) -> list[UsageRow]:
        return usage_rows(
            msgs, trace_id=trace_id, conversation_id=conv.id, turn=conv.turn,
            component=component, model_spec=spec, prompt_id=prompt,
            policy_version=self.policy.version, now=now, model_specs=specs,
        )  # fmt: skip

    async def _finish(
        self,
        store: Store,
        conv: Conversation,
        trace_id: str,
        started: float,
        reply: str,
        violations: list[str],
        rows: list[UsageRow],
        decision: dict[str, Any],
        *,
        handoff: bool,
        before_phase: Phase,
    ) -> TurnResult:
        now = self.clock.now()
        if violations:
            metrics.GUARDRAIL_BLOCKS.inc()
            payload = {"violations": violations}
            event = AuditEvent(conv.id, trace_id, conv.turn, "guardrail_blocked", payload, now)
            await store.add_event(event)
        await store.add_message(Message(conv.id, conv.turn, "agent", reply, trace_id, now, None))
        for row in rows:
            await store.add_usage(row)
        metrics.record_usage(rows)
        if handoff:
            metrics.HANDOFFS.inc()
        if conv.outcome and before_phase != conv.phase:
            metrics.OUTCOMES.labels(conv.outcome.split(":")[0]).inc()
        latency = {"latency_ms": int((time.perf_counter() - started) * 1000)}
        await store.add_event(
            AuditEvent(conv.id, trace_id, conv.turn, "turn_completed", latency, now)
        )
        await store.save_conversation(conv)
        return TurnResult(conv.id, reply, conv.phase, trace_id, decision)

    async def _talks_after_close(self, store: Store, conv: Conversation) -> bool:
        """A closed agreement, a handoff or a callback still gets answers (agent mode), once the
        identity was verified, within the per-conversation caps."""
        if self.settings.negotiation_mode != "agent" or conv.phase not in TALKING:
            return False
        if conv.phase in PAUSED and not identity_verified(conv):
            return False
        rt = self.runtime
        spent = sum(u.cost_micro_usd for u in await store.list_usage(conversation_id=conv.id))
        cap = round(rt["max_cost_usd_per_conversation"] * 1_000_000)
        return conv.turn < int(rt["max_turns_per_conversation"]) and spent < cap

    async def _on_table(self, store: Store, conv: Conversation) -> dict[str, str]:
        """What the assistant may quote without a tool: the options and the open proposal, or,
        once closed, the agreement as the debtor was told it."""
        if conv.phase == Phase.AGREEMENT_CLOSED:
            rows = await store.list_decisions(conv.id)
            return next((dict(d.facts) for d in reversed(rows) if d.action == "confirm"), {})
        facts = option_facts(conv.presented_options)
        p = await store.open_proposal(conv.id)
        if conv.phase not in PAUSED and not p:
            return facts
        debts = await store.list_debts(conv.debtor_id)
        today = local_now(self.clock).date()
        state = build_state(conv, await self._debtor(store, conv), debts, p, self.policy,
                            today, "")  # fmt: skip
        if conv.phase in PAUSED:  # why it paused, in plain words (no rule ids), and the debt
            rows = await store.list_decisions(conv.id)
            ended = (conv.outcome or "").split(":")[0]  # "callback:2026-12-10" -> "callback"
            why = next((d.explanation for d in reversed(rows) if d.action == ended), "")
            facts["situacao"] = why.split(": ", 1)[-1]
            facts |= {k: v for k, v in debt_facts(state).items() if v}  # none once disputed
        if p:
            facts["proposta_aberta"] = summary(p.option, list(state.quotes), p.first_due,
                                               p.expires_at)  # fmt: skip
        return facts

    async def _debtor(self, store: Store, conv: Conversation) -> Any:
        debtor = await store.get_debtor(conv.debtor_id)
        assert debtor is not None
        return debtor

    async def _negotiate(
        self,
        store: Store,
        conv: Conversation,
        debtor: Any,
        text: str,
        stored: str,
        trace_id: str,
        history: list[Message],
    ) -> TurnResult:
        """The assistant converses and calls tools; each tool is one engine decision (D1)."""
        started, now, settings, rt = (
            time.perf_counter(),
            self.clock.now(),
            self.settings,
            self.runtime,
        )
        prompt_id = load_prompt(
            "negotiator", self.prompt_root, settings.prompt_negotiator_version,
            agent_name=self.agent_name,
        ).id  # fmt: skip
        spec = route("negotiator", settings).spec
        before = replace(conv), replace(debtor)
        today = local_now(self.clock).date()
        context = await self._on_table(store, conv)
        decisions: list[tuple[Decision, dict[str, str]]] = []
        broken: list[Exception] = []

        one_at_a_time = asyncio.Lock()

        async def run_tool(
            signals: Signals, model: str = spec, note: str = "negociador"
        ) -> dict[str, Any]:
            # the model may send several calls in one response and they run in parallel: without
            # the lock two could pass the phase checks below before either applies
            async with one_at_a_time:
                return await decide_one(signals, model, note)

        async def decide_one(signals: Signals, model: str, note: str) -> dict[str, Any]:
            paused = conv.phase in PAUSED and before[0].phase in PAUSED  # since the turn began
            if conv.phase == Phase.AGREEMENT_CLOSED:
                return {"encerrada": True, "aviso": "acordo já fechado; nada muda por aqui. "
                        "Responda com o que está no `contexto`"}  # fmt: skip
            if paused and signals.intent not in (Intent.RESUME, Intent.OPT_OUT):
                return {"pausada": True, "aviso": "conversa com a equipe; para negociar de novo, "
                        "chame voltar_a_negociar se a pessoa pedir"}  # fmt: skip
            if conv.phase in TERMINAL and not paused:  # handed off or closed earlier in this turn
                return {"encerrada": True, "aviso": "conversa encerrada; só se despeça"}
            open_proposal = await store.open_proposal(conv.id)
            debts = await store.list_debts(debtor.id)
            state = build_state(conv, debtor, debts, open_proposal, self.policy, today, text)
            decision = decide(state, signals, self.policy, now)
            ctx = TurnContext(
                store, self.clock, self.payment, self.policy, conv, debtor, open_proposal,
                trace_id, prompt_id, signals, model, note,
            )  # fmt: skip
            try:
                extra = await apply(decision, ctx)
            except Exception as exc:
                broken.append(exc)
                raise
            decisions.append((decision, extra))
            return {"acao": decision.action.value, "fatos": {**decision.facts, **extra},
                    "fase": conv.phase.value}  # fmt: skip

        sink: list[ModelMessage] = []
        written: str | None = None
        try:
            async with asyncio.timeout(rt["turn_timeout_s"]):
                result = await negotiate(
                    text, conv.phase, context, history, settings,
                    prompt_root=self.prompt_root, run_tool=run_tool, agent_name=self.agent_name,
                    history_budget_tokens=rt.get("history_budget_tokens", HISTORY_BUDGET_TOKENS),
                    model=self.models.get("negotiator"), sink=sink,
                )  # fmt: skip
            written = tidy(result.text, text)
        except Exception as exc:  # noqa: BLE001 - see below: R25 or the engine's own text
            if broken or not decisions:  # a failed decision, or nothing decided: hand off
                log.exception("negotiation_failed", trace_id=trace_id, conversation_id=conv.id)
                await store.rollback()  # drops what this turn wrote
                conv, debtor = replace(before[0]), replace(before[1])
                if conv.phase in TERMINAL:  # already ended: no second handoff, the fixed reply
                    decisions = []
                else:
                    decision = _r25(f"falha do negociador ({type(exc).__name__})", conv.phase)
                    ctx = TurnContext(
                        store, self.clock, self.payment, self.policy, conv, debtor,
                        await store.open_proposal(conv.id), trace_id, prompt_id,
                        Signals(intent=Intent.OTHER), spec, decision.explanation,
                    )  # fmt: skip
                    decisions = [(decision, await apply(decision, ctx))]
        interp_sink: list[ModelMessage] = []
        reader = settings.model_interpreter
        if (
            not decisions
            and conv.phase in CONVERSING  # after the agreement there is nothing to decide
            and (written is None or check_reply(written, context, None, ()))
        ):
            # the assistant answered without asking the engine and the guardrail rejected it (a
            # weak model guessing): the engine reads the message itself, as in the pipeline
            try:
                async with asyncio.timeout(rt["turn_timeout_s"]):
                    read = await interpret(
                        text, conv.phase, await self._context(store, conv), settings,
                        prompt_root=self.prompt_root, model=self.models.get("interpreter"),
                        sink=interp_sink,
                    )  # fmt: skip
                reader = read.model_spec
                await run_tool(read.signals, read.model_spec, "intérprete: resposta sem o motor")
            except Exception:  # noqa: BLE001 - the context's template still answers
                log.warning("engine_read_failed", trace_id=trace_id, conversation_id=conv.id)
                if broken:  # apply failed half-way: drop it, as a failed decision does
                    await store.rollback()
                    conv, debtor = replace(before[0]), replace(before[1])
                decisions = []
        if before[0].phase in TERMINAL:  # kept for the team, as with the fixed reply
            closed = {"phase": before[0].phase.value}
            await store.add_event(
                AuditEvent(conv.id, trace_id, conv.turn, "message_after_close", closed, now)
            )
        await store.add_message(Message(conv.id, conv.turn, "debtor", stored, trace_id, now, None))

        facts = dict(context)
        for decision, extra in decisions:
            facts |= decision.facts | extra
        last = decisions[-1] if decisions else None
        proposal = next(((d, e) for d, e in decisions if d.action == Action.PROPOSE), None)
        violations: list[str] = []
        if proposal:  # the summary is fixed text (R18), like in the pipeline
            reply = template_reply(*proposal)
        else:
            if written is not None:
                done = {d.action for d, _ in decisions} | (
                    {DONE_BEFORE[before[0].phase]} if before[0].phase in DONE_BEFORE else set()
                )
                violations = check_reply(written, facts, last[0].action if last else None, done)
            if written is not None and not violations:
                reply = written
            elif not last and conv.phase in PAUSED:  # nothing decided: the pause, as before
                reply = CLOSED_REPLIES.get(conv.phase, CLOSED_REPLY)
            else:
                nothing = {
                    Phase.IDENTIFICATION: Action.ASK_IDENTITY,
                    Phase.AGREEMENT_CLOSED: Action.CONFIRM,  # the agreement, as it was confirmed
                }.get(conv.phase, Action.INFO)
                fallback = last or (Decision(nothing, (), None, "", {}, context), {})
                try:
                    reply = template_reply(*fallback)
                    bad = check_reply(reply, facts, fallback[0].action)
                except Exception as exc:  # noqa: BLE001 - never leave the debtor without a reply
                    bad = [f"template_error:{type(exc).__name__}"]
                if bad:
                    reply = SAFE_REPLY
                violations += bad
        rows = self._usage(sink, trace_id, conv, now, "negotiator", spec, prompt_id)
        rows += self._usage(interp_sink, trace_id, conv, now, "interpreter", reader, self._ids()[0])
        handoff = any(d.action == Action.HANDOFF for d, _ in decisions)
        return await self._finish(
            store, conv, trace_id, started, reply, violations, rows,
            _summary(last[0]) if last else CONVERSE, handoff=handoff,
            before_phase=before[0].phase,
        )  # fmt: skip
