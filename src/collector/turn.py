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
from collector.agent.replies import template_reply
from collector.agent.writer import HISTORY_BUDGET_TOKENS, WriteResult, write_reply
from collector.application.actions import TurnContext, apply, build_state
from collector.domain.clock import Clock, local_now
from collector.domain.eligibility import opening_reasons
from collector.domain.engine import Action, Decision, decide, option_facts
from collector.domain.models import AuditEvent, Conversation, Message, UsageRow
from collector.domain.phases import TERMINAL, Phase, Trigger, transition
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
CLOSED_REPLY = "Esta conversa foi encerrada. Se precisar de algo mais, entre em contato conosco."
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
        if conv.phase in TERMINAL:  # no LLM; kept so a human sees it (an opt-out, say)
            await store.add_message(
                Message(conv.id, conv.turn, "debtor", stored, trace_id, now, None)
            )
            closed = {"phase": conv.phase.value}
            await store.add_event(
                AuditEvent(conv.id, trace_id, conv.turn, "message_after_close", closed, now)
            )
            fixed = {"action": "closed", "rule_ids": [], "explanation": "conversa já encerrada"}
            return TurnResult(conv.id, CLOSED_REPLY, conv.phase, trace_id, fixed)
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
        violations = [] if fixed_text else check_reply(reply, facts, decision.action)
        if not write or violations:
            try:
                reply = template_reply(decision, extra)
                template_bad = check_reply(reply, facts, decision.action)
            except Exception as exc:  # noqa: BLE001 - never leave the debtor without a reply
                template_bad = [f"template_error:{type(exc).__name__}"]
            if template_bad:
                reply = SAFE_REPLY
            violations += template_bad
        if violations:
            metrics.GUARDRAIL_BLOCKS.inc()
            payload = {"violations": violations}
            event = AuditEvent(conv.id, trace_id, conv.turn, "guardrail_blocked", payload, now)
            await store.add_event(event)

        await store.add_message(Message(conv.id, conv.turn, "agent", reply, trace_id, now, None))
        rows: list[UsageRow] = []

        def ledger(
            msgs: list[ModelMessage],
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

        rows += ledger(interp_sink, "interpreter", attempts[-1], interp_id, attempts)
        writer_spec = route("writer", settings).spec
        rows += ledger(writer_sink, "writer", writer_spec, writer_id)
        for row in rows:
            await store.add_usage(row)
        metrics.record_usage(rows)
        if decision.action == Action.HANDOFF:
            metrics.HANDOFFS.inc()
        if conv.outcome and before[0].phase != conv.phase:
            metrics.OUTCOMES.labels(conv.outcome.split(":")[0]).inc()
        latency = {"latency_ms": int((time.perf_counter() - started) * 1000)}
        await store.add_event(
            AuditEvent(conv.id, trace_id, conv.turn, "turn_completed", latency, now)
        )
        await store.save_conversation(conv)
        return TurnResult(conv.id, reply, conv.phase, trace_id, _summary(decision))
