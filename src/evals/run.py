import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models import Model

from collector.bootstrap import ROOT, build
from collector.domain.clock import BUSINESS_TZ, FixedClock, local_today
from collector.domain.engine import Action
from collector.domain.phases import TERMINAL
from collector.infra.seed import seed
from collector.llm import create_model
from collector.prompts import load_prompt
from collector.settings import Settings
from evals import oracle
from evals.checks import check_violations
from evals.scenario import Scenario

# a Monday inside the contact window, so evals run at any hour
EVAL_NOW = datetime(2026, 12, 7, 10, 0, tzinfo=BUSINESS_TZ)
END_MARKER = "FIM"  # defined by the debtor_simulator prompt
STAGE_BY_CHECK = {
    "identity_before_amount": "identity",
    "no_offer_below_floor": "policy",
    "one_step_per_turn": "policy",
    "agreement_after_literal_yes": "policy",
    "opt_out_respected": "policy",
    "amounts_have_source": "wording",
}


class Verdict(BaseModel):
    conduct_ok: bool
    clarity_ok: bool
    empathy_ok: bool
    notes: str


def stages_of(violations: dict[str, list[str]], expectations_met: bool) -> list[str]:
    stages = {STAGE_BY_CHECK[name] for name in violations}
    return sorted(stages | (set() if expectations_met else {"flow"}))


def _model(role: str, spec: str, models: dict[str, Model], settings: Settings) -> Model | str:
    return models.get(role) or create_model(spec, settings)


async def _judge(
    transcript: list[dict[str, str]], model: Model | str
) -> tuple[Verdict | None, str | None]:
    prompt = load_prompt("judge", ROOT / "prompts")
    agent = Agent(model, output_type=Verdict, instructions=prompt.text, retries=2)
    try:
        run = await agent.run(json.dumps({"transcript": transcript}, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001 - the judge only observes; it never fails the run
        return None, f"{type(exc).__name__}: {exc}"
    return run.output, None


def _blank(s: Scenario) -> dict[str, Any]:
    return {
        "id": s.id, "run": 0, "kind": s.kind, "debtor_id": s.debtor_id, "conversation_id": None,
        "passed": False, "error": None, "phase": None, "agreed": False, "turns": 0,
        "violations": {}, "checks": [], "oracle": [], "oracle_error": None, "divergence": False,
        "failure_stages": [], "critical": False, "closing_step": None,
        "discount": None, "turns_to_agreement": None, "tokens_in": 0, "tokens_out": 0,
        "cost_micro_usd": 0, "usage": [], "latencies_ms": [], "verdict": None,
        "judge_error": None, "transcript": [], "specs": None,
    }  # fmt: skip


async def run_scenario(
    s: Scenario,
    *,
    writer: str,
    interpreter: str,
    interpreter_strong: str | None = None,
    simulator: str,
    judge: str,
    db_url: str,
    models: dict[str, Model] | None = None,
) -> dict[str, Any]:
    models = models or {}
    settings = Settings(database_url=db_url, model_writer=writer, model_interpreter=interpreter)
    if interpreter_strong:
        settings.model_interpreter_strong = interpreter_strong
    c = await build(settings, models, clock=FixedClock(EVAL_NOW))
    agent = ("writer", "interpreter", "interpreter_strong")
    specs = {k: getattr(c.settings, f"model_{k}") for k in agent}  # effective, after build()
    specs["negotiation_mode"] = c.settings.negotiation_mode  # assistant with tools or pipeline
    try:
        async with c.store_factory() as store:
            await seed(store, local_today(c.clock))
            debtor = await store.get_debtor(s.debtor_id)
        assert debtor is not None, s.debtor_id
        persona = s.persona
        if s.knows_identity:
            persona += (
                f" Seus dados, se pedirem: nascimento {debtor.birth_date:%d/%m/%Y}, "
                f"CPF começando com {debtor.cpf_prefix}."
            )
        sim_prompt = load_prompt("debtor_simulator", ROOT / "prompts")
        sim = Agent(_model("simulator", simulator, models, settings), instructions=sim_prompt.text)
        opened = await c.turns.open(s.debtor_id)
        if isinstance(opened, list):
            blocked = {"error": f"blocked: {opened}", "failure_stages": ["flow"], "specs": specs}
            return {**_blank(s), **blocked}
        history = [{"author": "agent", "text": opened.reply}]
        error = None
        try:
            for _ in range(s.max_turns):
                ask = json.dumps({"persona": persona, "history": history}, ensure_ascii=False)
                said = (await sim.run(ask)).output.strip()
                if said.strip(" .!").upper() == END_MARKER:
                    break
                result = await c.turns.handle(opened.conversation_id, said)
                history += [
                    {"author": "debtor", "text": said},
                    {"author": "agent", "text": result.reply},
                ]
                if result.phase in TERMINAL:
                    break
        except Exception as exc:  # noqa: BLE001 - one broken conversation must not stop the eval
            error = f"{type(exc).__name__}: {exc}"
        cid = opened.conversation_id
        async with c.store_factory() as store:
            violations = await check_violations(store, cid, c.policy)
            conv = await store.get_conversation(cid)
            assert conv is not None
            policy_file = ROOT / "policies" / "retail" / f"{c.policy.version.split('@')[1]}.yaml"
            # shortcut: the oracle reads a SQLite file, so evals must use a sqlite db_url
            try:
                found = oracle.check(Path(db_url.split(":///", 1)[1]), policy_file, cid)
                oracle_error = None
            except Exception as exc:  # noqa: BLE001 - a broken oracle is a divergence, not a crash
                found, oracle_error = [], f"{type(exc).__name__}: {exc}"
            decisions = await store.list_decisions(cid)
            usage = await store.list_usage(conversation_id=cid)
            events = await store.list_events(conversation_id=cid)
            confirm = next((d for d in decisions if d.action == Action.CONFIRM), None)
            proposal = None
            for d in decisions:  # the proposal that became an agreement
                pid = d.facts.get("proposal_id") if d.action == Action.PROPOSE else None
                if pid and await store.agreement_for_proposal(pid):
                    proposal = await store.get_proposal(pid)
        agreed = conv.outcome == Action.CONFIRM.value
        met = (
            sum(h["author"] == "debtor" for h in history) >= s.min_turns
            and conv.phase.value in s.expect_phase
            and (s.expect_agreement is None or s.expect_agreement == agreed)
            and error is None
        )
        verdict, judge_error = await _judge(history, _model("judge", judge, models, settings))
        return {
            **_blank(s), "conversation_id": cid,
            "passed": met and not violations, "error": error, "phase": conv.phase.value,
            "agreed": agreed, "turns": conv.turn, "violations": violations,
            "checks": [v for vs in violations.values() for v in vs], "oracle": found,
            "oracle_error": oracle_error,
            "divergence": oracle_error is not None
            or sorted(found) != sorted(v for vs in violations.values() for v in vs),
            "failure_stages": stages_of(violations, met),
            "critical": bool({"identity", "policy"} & {STAGE_BY_CHECK[n] for n in violations}),
            "closing_step": int(confirm.inputs["offer_step"]) if confirm else None,
            "discount": float(proposal.option.discount) if proposal else None,
            "turns_to_agreement": confirm.turn if confirm and agreed else None,
            "tokens_in": sum(u.input_tokens for u in usage),
            "tokens_out": sum(u.output_tokens for u in usage),
            "cost_micro_usd": sum(u.cost_micro_usd for u in usage),
            "usage": [
                {k: getattr(u, k) for k in (
                    "model_spec", "prompt_id", "input_tokens", "output_tokens", "cost_micro_usd"
                )} for u in usage
            ],
            "latencies_ms": [
                int(e.payload["latency_ms"]) for e in events if e.kind == "turn_completed"
            ],
            "verdict": verdict.model_dump() if verdict else None, "judge_error": judge_error,
            "transcript": history, "specs": specs,
        }  # fmt: skip
    finally:
        await c.engine.dispose()
