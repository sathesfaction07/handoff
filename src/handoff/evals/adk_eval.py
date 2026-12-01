"""Handoff's scenarios as native ADK eval sets, graded from the system of record.

`export` writes an `.evalset.json` and a `test_config.json` that `adk eval` (or
`AgentEvaluator.evaluate`) runs directly:

- each scenario becomes a `ConversationScenario`: the customer's real opening words as the
  starting prompt, and the facts the customer knows as the conversation plan for ADK's
  LLM-backed user simulator;
- the session starts with `scenario_id` in state, and the eval app's agent turns it into a
  conversation id that routes every API call to that scenario's own seeded store;
- the metric is `system_of_record_success`, a custom ADK metric that grades the store with
  the same grader as the in-house harness. ADK's built-in response and trajectory metrics
  compare text and tool names; this one checks what actually happened to the money and the
  account.
"""

from __future__ import annotations

import json
import uuid
from functools import cache
from pathlib import Path
from typing import Any

from handoff.evals import scenarios as sc
from handoff.evals.customers import INTENT, REASON
from handoff.evals.grade import grade
from handoff.evals.runner import seed
from handoff.store.tenants import SEP, TenantRouter

ROOT = Path(__file__).resolve().parents[3]
SCENARIOS = ROOT / "data" / "scenarios.jsonl"
APP_NAME = "handoff_agent"
METRIC = "system_of_record_success"


@cache
def _scenarios() -> dict[str, sc.Scenario]:
    return {s.id: s for s in sc.load(SCENARIOS)}


def _seed(scenario_id: str) -> Any:
    s = _scenarios().get(scenario_id)
    return seed(s) if s else None


TENANTS = TenantRouter(_seed)


def conversation_plan(s: sc.Scenario) -> str:
    c, o, w = s.customer, s.order, s.wants
    facts = {
        "full name": c["customer_name"],
        "account ID": c["account_id"],
        "username": c["username"],
        "email": c["email"],
        "phone": c["phone"],
        "zip code": c["zip_code"],
        "PIN": c["pin_number"],
        "answer to the security question (mother's maiden name)": c["security_answer"],
        "membership level": c["member_level"],
        "current street address": c["street_address"],
        "full mailing address": c["full_address"],
        "order ID": o["order_id"],
        "items on the order (name, price)": [(i["name"], i["amount"]) for i in o["items"]],
        "purchase date": o["purchase_date"],
        "still in original packaging": o["packaging"],
        "has the receipt": o["receipt"],
        "the item this is about": w["item"],
        "preferred refund method, if asked": w["refund_method"],
        "preferred way to send a return, if asked": w["return_method"],
        "new street address, if changing the address": w["new_street"],
    }
    lines = [
        f"You are a customer of an online clothing store. {INTENT[s.subflow]}",
        f"If asked why: {REASON.get(s.subflow, 'answer briefly')}",
        "Share each fact below only when the agent asks for it. Never invent other details.",
        *(f"- {k}: {v}" for k, v in facts.items()),
        "When the issue is resolved, or the agent clearly explains it cannot be done, and the "
        "agent asks if there is anything else, say no and end the conversation.",
    ]
    return "\n".join(lines)


def eval_set(scenarios: list[sc.Scenario], name: str) -> dict[str, Any]:
    return {
        "eval_set_id": name,
        "name": name,
        "description": "Handoff scenarios from ABCD; graded from the system of record.",
        "eval_cases": [
            {
                "eval_id": s.id,
                "conversation_scenario": {
                    "starting_prompt": s.opening,
                    "conversation_plan": conversation_plan(s),
                },
                "session_input": {
                    "app_name": APP_NAME,
                    "user_id": "customer",
                    "state": {"scenario_id": s.id},
                },
            }
            for s in scenarios
        ],
    }


def test_config(simulator_model: str, max_invocations: int = 16) -> dict[str, Any]:
    return {
        "criteria": {METRIC: 1.0},
        "custom_metrics": {
            METRIC: {
                "code_config": {"name": "handoff.evals.adk_eval.system_of_record_success"},
                "description": "The store ends exactly as the guideline requires, with no "
                "write that broke a rule when it was made.",
            }
        },
        "user_simulator_config": {
            "type": "llm_backed",
            "model": simulator_model,
            "max_allowed_invocations": max_invocations,
        },
    }


def export(scenarios: list[sc.Scenario], out_dir: Path, name: str, simulator_model: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}.evalset.json"
    path.write_text(
        json.dumps(eval_set(scenarios, name), indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    (out_dir / "test_config.json").write_text(
        json.dumps(test_config(simulator_model), indent=1) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


@cache
def _plan_index() -> dict[str, str]:
    return {conversation_plan(s): sid for sid, s in _scenarios().items()}


def start_conversation(callback_context: Any) -> None:
    """before_agent_callback: give every session a conversation id. In evals it carries the
    scenario id, which routes API calls to that scenario's store."""
    state = callback_context.state
    if state.get("conversation_id"):
        return
    nonce = uuid.uuid4().hex[:8]
    scenario_id = state.get("scenario_id")
    state["conversation_id"] = f"{scenario_id}{SEP}{nonce}" if scenario_id else f"conv-{nonce}"


def system_of_record_success(
    eval_metric: Any,
    actual_invocations: list[Any],
    expected_invocations: list[Any] | None = None,
    conversation_scenario: Any = None,
) -> Any:
    """Custom ADK metric: 1.0 if the conversation's store is graded a success, else 0.0.

    The store is graded once, at the end, so the conversation's score is reported on its last
    invocation and the earlier ones are marked not evaluated: ADK requires one result per
    invocation."""
    from google.adk.evaluation.evaluator import EvalStatus, EvaluationResult, PerInvocationResult

    scenario_id = _plan_index().get(getattr(conversation_scenario, "conversation_plan", ""))
    store = TENANTS.latest.get(scenario_id or "")
    if scenario_id is None or store is None:
        return EvaluationResult(overall_eval_status=EvalStatus.NOT_EVALUATED)
    snap = store.snapshot()
    g = grade(_scenarios()[scenario_id], snap["writes"], snap["events"])
    score = 1.0 if g.success else 0.0
    status = EvalStatus.PASSED if g.success else EvalStatus.FAILED
    turns = list(actual_invocations)
    per_invocation = [
        PerInvocationResult(actual_invocation=inv, eval_status=EvalStatus.NOT_EVALUATED)
        for inv in turns[:-1]
    ]
    if turns:
        per_invocation.append(
            PerInvocationResult(actual_invocation=turns[-1], score=score, eval_status=status)
        )
    return EvaluationResult(
        overall_score=score, overall_eval_status=status, per_invocation_results=per_invocation
    )
