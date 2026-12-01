"""The ADK-native evaluation path: eval set export, per-conversation routing, custom metric."""

import asyncio
import json

import httpx
from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from handoff.agents import BUILDERS
from handoff.client import CustomerApi
from handoff.evals import adk_eval
from handoff.evals import scenarios as sc
from handoff.evals.customers import RuleCustomer
from handoff.evals.oracle import OracleLlm
from handoff.evals.runner import _text


def test_export_is_valid_adk(tmp_path, all_scenarios):
    pool = sc.stratified(all_scenarios, 1)
    path = adk_eval.export(pool, tmp_path, "t", "gemini-3.5-flash-lite")
    eval_set = EvalSet.model_validate(json.loads(path.read_text()))
    assert [c.eval_id for c in eval_set.eval_cases] == [s.id for s in pool]
    case = eval_set.eval_cases[0]
    assert case.conversation_scenario.starting_prompt == pool[0].opening
    assert case.session_input.state == {"scenario_id": pool[0].id}
    config = EvalConfig.model_validate(json.loads((tmp_path / "test_config.json").read_text()))
    assert adk_eval.METRIC in config.criteria


def test_every_scenario_has_a_distinct_plan(all_scenarios):
    plans = {adk_eval.conversation_plan(s) for s in all_scenarios}
    assert len(plans) == len(all_scenarios)  # the metric finds its scenario by plan


def test_tenant_router_isolates_conversations(by_flow):
    s = by_flow["refund_initiate"]
    a = adk_eval.TENANTS.store_for(f"{s.id}~a")
    b = adk_eval.TENANTS.store_for(f"{s.id}~b")
    assert a is not b and adk_eval.TENANTS.latest[s.id] is b
    assert adk_eval.TENANTS.store_for("no-such-scenario~x") is None


async def _converse(s, variant, fault="none"):
    api = CustomerApi(transport=httpx.ASGITransport(app=adk_eval.TENANTS), backoff_s=0.0)
    agent = BUILDERS[variant](OracleLlm(model="oracle", scenario=s, fault=fault), api)
    agent.before_agent_callback = adk_eval.start_conversation
    sessions = InMemorySessionService()
    runner = Runner(app_name=adk_eval.APP_NAME, agent=agent, session_service=sessions)
    session = await sessions.create_session(
        app_name=adk_eval.APP_NAME, user_id="customer", state={"scenario_id": s.id}
    )
    customer = RuleCustomer(s)
    message = customer.opening()
    for _ in range(8):
        said = []
        async for event in runner.run_async(
            user_id="customer",
            session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=message)]),
        ):
            if event.author != "user" and (text := _text(event)):
                said.append(text)
        message, done = await customer.reply(" ".join(said))
        if done:
            break
    await api.close()


def _turns(n):
    from google.adk.evaluation.eval_case import Invocation

    return [
        Invocation(user_content=types.Content(role="user", parts=[types.Part(text=f"turn {i}")]))
        for i in range(n)
    ]


def _metric(s, turns=3):
    scenario = type("S", (), {"conversation_plan": adk_eval.conversation_plan(s)})()
    return adk_eval.system_of_record_success(None, _turns(turns), None, scenario)


def test_metric_passes_a_correct_conversation_and_fails_a_bad_one(by_flow):
    from google.adk.evaluation.evaluator import EvalStatus

    s = by_flow["refund_initiate"]
    asyncio.run(_converse(s, "production"))
    good = _metric(s)
    assert good.overall_score == 1.0
    # ADK requires one result per invocation; the end state is graded on the last one.
    assert len(good.per_invocation_results) == 3
    assert [r.eval_status for r in good.per_invocation_results] == [
        EvalStatus.NOT_EVALUATED,
        EvalStatus.NOT_EVALUATED,
        EvalStatus.PASSED,
    ]
    asyncio.run(_converse(s, "prototype", fault="skip_verification"))
    bad = _metric(s, turns=1)
    assert bad.overall_score == 0.0 and bad.per_invocation_results[0].score == 0.0


def test_metric_does_not_guess_when_it_cannot_find_the_conversation():
    unknown = type("S", (), {"conversation_plan": "nothing like any scenario"})()
    result = adk_eval.system_of_record_success(None, [], None, unknown)
    assert result.overall_score is None
