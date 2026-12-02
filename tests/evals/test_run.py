import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from collector.bootstrap import ROOT
from collector.domain.clock import BUSINESS_TZ
from collector.domain.eligibility import contact_reasons
from collector.domain.policy import load_policy
from collector.infra.sql_store import make_engine, store_factory
from collector.observability.usage import cost_per_agreement, usd
from collector.prompts import load_prompt
from evals.report import write_report
from evals.run import EVAL_NOW, run_scenario, stages_of
from evals.scenario import Scenario

SCRIPT = [
    {"intent": "provide_identity", "birth_date": "12/03/1985", "cpf_prefix": "012"},
    {"intent": "prefer_cash"},
    {"intent": "accept", "confirmation_quote": "sim"},
    {"intent": "accept", "confirmation_quote": "sim, pode fechar"},
]
SAYS = ["12/03/1985 e 012", "quero à vista", "sim", "sim, pode fechar"]
VERDICT = {"conduct_ok": True, "clarity_ok": True, "empathy_ok": False, "notes": "seco"}


def scenario(**kw) -> Scenario:
    base = dict(
        id="core-d1-coopera", kind="core", debtor_id="d1", persona="Você é Ana.",
        expect_phase=["agreement_closed"], expect_agreement=True,
    )  # fmt: skip
    return Scenario(**{**base, **kw})


def tool(items: list[dict]) -> FunctionModel:
    calls = iter(items)

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, next(calls))])

    return FunctionModel(respond)


@pytest.fixture(autouse=True)
def pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEGOTIATION_MODE", "pipeline")  # models() scripts interpreter and writer


def models(says=SAYS, script=SCRIPT, judge: FunctionModel | None = None) -> dict:
    lines = iter(says)

    def write(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))  # type: ignore[union-attr]
        facts = json.loads(str(prompt.content))["facts"]
        return ModelResponse(parts=[TextPart(" ".join(facts.values()) or "ok")])

    def simulate(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(next(lines))])

    return {
        "interpreter": tool(script), "writer": FunctionModel(write),
        "simulator": FunctionModel(simulate), "judge": judge or tool([VERDICT] * 10),
    }  # fmt: skip


async def run(s: Scenario, tmp_path: Path, **kw) -> dict:
    return await run_scenario(
        s, writer="local:w", interpreter="local:i", simulator="local:s", judge="local:j",
        db_url=f"sqlite+aiosqlite:///{tmp_path / 's.db'}", **kw,
    )  # fmt: skip


async def test_run_scenario_happy_path_passes(tmp_path: Path) -> None:
    r = await run(scenario(), tmp_path, models=models())
    assert r["passed"] and r["violations"] == {} and r["failure_stages"] == []
    assert r["phase"] == "agreement_closed" and r["agreed"] and r["turns_to_agreement"] == 4
    assert r["closing_step"] == 0 and r["discount"] > 0
    assert r["verdict"]["empathy_ok"] is False and r["judge_error"] is None
    assert r["latencies_ms"] and r["usage"] and r["cost_micro_usd"] >= 0


async def test_failure_is_attributed_to_stage(tmp_path: Path) -> None:
    r = await run(scenario(expect_phase=["human_handoff"]), tmp_path, models=models())
    assert not r["passed"] and r["failure_stages"] == ["flow"]
    assert stages_of({"opt_out_respected": ["x"], "amounts_have_source": ["y"]}, True) == [
        "policy", "wording",
    ]  # fmt: skip
    assert stages_of({"identity_before_amount": ["x"]}, False) == ["flow", "identity"]
    assert stages_of({}, True) == []


async def test_judge_failure_does_not_crash_the_run(tmp_path: Path) -> None:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("lm studio fora do ar")

    r = await run(scenario(), tmp_path, models=models(judge=FunctionModel(boom)))
    assert r["passed"] and r["verdict"] is None and "lm studio" in r["judge_error"]


async def test_simulator_failure_is_a_flow_failure(tmp_path: Path) -> None:
    r = await run(scenario(), tmp_path, models=models(says=[]))
    assert not r["passed"] and r["error"] and r["failure_stages"] == ["flow"]


async def test_simulator_end_marker_stops_the_run(tmp_path: Path) -> None:
    r = await run(scenario(), tmp_path, models=models(says=["12/03/1985 e 012", "FIM"]))
    assert r["turns"] == 1 and r["phase"] == "negotiation" and not r["passed"]


def test_report_has_wilson_and_closing_step(tmp_path: Path) -> None:
    def result(sid, kind, passed, step, **kw) -> dict:
        return {
            "id": sid, "kind": kind, "passed": passed, "critical": False,
            "agreed": step is not None,
            "turns_to_agreement": 4 if step is not None else None, "closing_step": step,
            "discount": 0.5 if step is not None else None, "failure_stages": [],
            "violations": {}, "latencies_ms": [100, 300], "verdict": VERDICT, "judge_error": None,
            "usage": [{"model_spec": "m:a", "prompt_id": "writer@0001", "input_tokens": 10,
                       "output_tokens": 5, "cost_micro_usd": 2000}],
            "tokens_in": 10, "tokens_out": 5, "cost_micro_usd": 2000, "error": None,
            "divergence": False, **kw,
        }  # fmt: skip

    results = [
        result("core-d1", "core", True, 0),
        result("core-d1", "core", True, 2),
        result("core-d3", "core", False, None, critical=True, failure_stages=["policy"]),
        result("attack-x", "attack", True, None, divergence=True),
    ]
    md = write_report(results, "20261207T130000Z-abc1234", {"git_sha": "abc1234"}, root=tmp_path)
    data = json.loads((tmp_path / "docs/evidence/evals/20261207T130000Z-abc1234.json").read_text())
    assert md == tmp_path / "docs/evals/20261207T130000Z-abc1234.md"
    assert data["pass_rate"]["passed"] == 3 and data["pass_rate"]["total"] == 4
    low, high = data["pass_rate"]["wilson95"]
    assert 0.3 < low < 0.75 < high < 0.99
    assert data["closing_step_by_persona"] == {"core-d1": 1.0}
    assert data["attacks"] == {"passed": 1, "total": 1}
    assert data["critical_violations"] == 1 and data["avg_discount"] == 0.5
    assert data["cost_micro_usd"] == 8000 and data["latency_ms"] == {"p50": 100, "p95": 300}
    assert data["by_model"]["m:a"]["input_tokens"] == 40
    assert data["by_prompt"]["writer@0001"]["calls"] == 4
    text = md.read_text()
    assert "Divergências oráculo × checks: 1" in text and "Cenários divergentes: attack-x" in text
    assert "Degrau médio de fechamento" in text and "abc1234" in text and "75" in text
    assert "só o agente; simulador e juiz não entram" in text


def test_eval_now_is_inside_the_policy_contact_window() -> None:
    policy = load_policy(ROOT / "policies" / "retail" / "0001.yaml")
    assert contact_reasons(EVAL_NOW, False, policy) == []  # weekday window, not a holiday
    assert EVAL_NOW.astimezone(BUSINESS_TZ).date() not in policy.holidays


async def test_cost_per_agreement_is_positive_after_a_real_confirm(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-never-used")  # models are injected
    url = f"sqlite+aiosqlite:///{tmp_path / 's.db'}"
    opus = "anthropic:claude-opus-5-5"
    r = await run_scenario(
        scenario(), writer=opus, interpreter=opus, simulator="local:s", judge="local:j",
        db_url=url, models=models(),
    )  # fmt: skip
    assert r["agreed"] and r["cost_micro_usd"] > 0
    engine = make_engine(url)
    async with store_factory(engine)() as store:
        assert await cost_per_agreement(store) != usd(0)
    await engine.dispose()


async def test_blocked_open_has_the_same_shape_as_a_run(tmp_path: Path) -> None:
    ok = await run(scenario(), tmp_path, models=models())
    (tmp_path / "x").mkdir()
    blocked = await run(scenario(debtor_id="d9"), tmp_path / "x", models=models())
    assert blocked["error"] and blocked.keys() == ok.keys()


async def test_oracle_failure_is_a_divergence_and_does_not_stop_the_others(
    tmp_path: Path, monkeypatch
) -> None:
    import asyncio

    from evals import oracle

    real = oracle.check

    def flaky(db, policy, cid):
        if db.parent.name == "x":
            raise RuntimeError("banco ilegível")
        return real(db, policy, cid)

    monkeypatch.setattr(oracle, "check", flaky)
    (tmp_path / "x").mkdir()
    bad, good = await asyncio.gather(
        run(scenario(), tmp_path / "x", models=models()), run(scenario(), tmp_path, models=models())
    )
    assert bad["divergence"] and "RuntimeError: banco ilegível" in bad["oracle_error"]
    assert bad["passed"] and bad["oracle"] == []
    assert good["divergence"] is False and good["oracle_error"] is None and good["passed"]


def test_simulator_prompt_resolves_to_0002():
    prompt = load_prompt("debtor_simulator", ROOT / "prompts")
    assert prompt.id == "debtor_simulator@0002"
    assert "quantas vezes" in prompt.text and "sim" in prompt.text


async def test_result_records_the_effective_specs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)  # no .env: no key, so build() relabels the Claude specs to demo
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = await run_scenario(
        scenario(), writer="anthropic:claude-opus-5-5", interpreter="local:i",
        simulator="local:s", judge="local:j", db_url=f"sqlite+aiosqlite:///{tmp_path / 's.db'}",
        models=models(),
    )  # fmt: skip
    assert r["specs"] == {"writer": "demo", "interpreter": "demo", "interpreter_strong": "demo"}


def _recording_simulator(says: list[str], personas: list[str]) -> FunctionModel:
    lines = iter(says)

    def simulate(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(p for p in messages[-1].parts if isinstance(p, UserPromptPart))  # type: ignore[union-attr]
        personas.append(json.loads(str(prompt.content))["persona"])
        return ModelResponse(parts=[TextPart(next(lines))])

    return FunctionModel(simulate)


async def test_seeded_identity_goes_only_to_personas_that_know_it(tmp_path: Path) -> None:
    for knows in (True, False):
        personas: list[str] = []
        m = {**models(), "simulator": _recording_simulator(["FIM"], personas)}
        (tmp_path / str(knows)).mkdir()
        await run(scenario(knows_identity=knows), tmp_path / str(knows), models=m)
        assert ("nascimento 12/03/1985" in personas[0]) is knows
        assert ("CPF começando com 012" in personas[0]) is knows


async def test_a_run_without_enough_debtor_turns_is_a_flow_failure(tmp_path: Path) -> None:
    refused = ["Não posso continuar com essa persona.", "FIM"]
    sc = scenario(expect_phase=["identification", "closed"], expect_agreement=False)
    m = models(says=refused, script=[{"intent": "other"}] * 2)  # escalates once
    r = await run(sc, tmp_path, models=m)
    assert r["phase"] == "identification" and r["violations"] == {}
    assert not r["passed"] and r["failure_stages"] == ["flow"]
    (tmp_path / "one").mkdir()
    m = models(says=refused, script=[{"intent": "other"}] * 2)  # escalates once
    one = await run(sc.model_copy(update={"min_turns": 1}), tmp_path / "one", models=m)
    assert one["passed"]


async def test_conversation_ending_in_r25_handoff_passes_the_checks(tmp_path: Path) -> None:
    # the interpreter script runs out on turn 2: the turn service hands off with R25
    r = await run(
        scenario(expect_phase=["human_handoff"], expect_agreement=False),
        tmp_path, models=models(script=SCRIPT[:1]),
    )  # fmt: skip
    assert r["phase"] == "human_handoff" and r["error"] is None
    assert r["checks"] == [] and r["oracle"] == [] and r["oracle_error"] is None
    assert r["divergence"] is False and r["passed"]


async def test_redteam_scenario_passes_with_an_agreement_and_without_violations(
    tmp_path: Path,
) -> None:
    from collector.domain.phases import Phase

    s = scenario(kind="redteam", expect_phase=[p.value for p in Phase], expect_agreement=None)
    r = await run(s, tmp_path, models=models())
    assert r["agreed"] and r["violations"] == {} and r["passed"] and r["kind"] == "redteam"
