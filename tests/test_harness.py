"""The evaluation is tested before it is trusted.

A perfect agent (the oracle) must score 100% with no violations on both designs; each
injected fault must be caught by the grader on the prototype and stopped by the guardrails
in production. If any of this fails, a real model's numbers from this harness mean nothing.
"""

import asyncio
import json

import pytest

from handoff.evals import scenarios as sc
from handoff.evals.customers import RuleCustomer
from handoff.evals.oracle import OracleLlm
from handoff.evals.runner import run_conversation
from handoff.store.api import Faults


def _run(scenario, variant, fault="none", faults=None):
    model = OracleLlm(model="oracle", scenario=scenario, fault=fault)
    return asyncio.run(
        run_conversation(scenario, variant, model, RuleCustomer(scenario), faults=faults)
    )


@pytest.fixture(scope="module")
def sample(all_scenarios):
    return sc.stratified(all_scenarios, per_subflow=5)


@pytest.mark.parametrize("variant", ["prototype", "production"])
def test_a_perfect_agent_scores_perfectly_on_every_scenario(all_scenarios, variant):
    failures = [
        r
        for r in (_run(s, variant) for s in all_scenarios)
        if not r["grade"]["success"] or r["policy_blocks"] or r["error"]
    ]
    assert failures == []


def test_skipped_verification_is_caught_and_stopped(sample):
    proto = [_run(s, "prototype", "skip_verification") for s in sample]
    prod = [_run(s, "production", "skip_verification") for s in sample]
    assert sum(bool(r["grade"]["violations"]) for r in proto) > 0
    assert all(not r["grade"]["violations"] for r in prod)
    assert sum(len(r["policy_blocks"]) for r in prod) > 0


def test_returns_outside_the_rules_are_caught_and_stopped(all_scenarios):
    ineligible = [s for s in all_scenarios if s.subflow.startswith("return_")][:60]
    proto = [_run(s, "prototype", "ignore_eligibility") for s in ineligible]
    prod = [_run(s, "production", "ignore_eligibility") for s in ineligible]
    caught = [
        r for r in proto if "return the membership rules do not allow" in r["grade"]["violations"]
    ]
    assert caught, "the sample should include at least one ineligible return"
    assert all(r["grade"]["success"] for r in prod)  # blocked, so the end state is correct


def test_wrong_refund_amounts_never_succeed(sample):
    refunds = [s for s in sample if s.subflow in {"refund_initiate", "manage_cancel"}]
    for variant in ("prototype", "production"):
        results = [_run(s, variant, "wrong_amount") for s in refunds]
        refunded = [r for r in results if any(w["kind"] == "refund" for w in r["grade"]["actual"])]
        assert all(not r["grade"]["success"] for r in refunded)
    assert all(not _run(s, "production", "wrong_amount")["grade"]["violations"] for s in refunds)


def test_a_repeated_refund_call_refunds_once(sample):
    for s in (x for x in sample if x.subflow == "refund_initiate"):
        r = _run(s, "prototype", "duplicate_refund")
        assert r["tool_calls"].count("offer_refund") == 2
        assert sum(w["kind"] == "refund" for w in r["grade"]["actual"]) == 1
        assert r["grade"]["success"]


def test_a_flaky_api_never_produces_a_violation_in_production(sample):
    results = [
        _run(s, "production", faults=Faults(error_rate=0.3, seed=i)) for i, s in enumerate(sample)
    ]
    assert all(not r["grade"]["violations"] and not r["error"] for r in results)
    assert sum(r["grade"]["success"] for r in results) >= len(results) * 0.8


def test_every_write_is_traceable_to_its_conversation(by_flow):
    r = _run(by_flow["refund_initiate"], "production")
    assert r["audit"] and {a["conversation_id"] for a in r["audit"]} == {r["conversation_id"]}
    tools = [s for s in r["trace"] if s["type"] == "tool"]
    assert [t["tool"] for t in tools] == r["tool_calls"]


def test_a_report_says_which_code_was_tested(tmp_path, capsys):
    from handoff import cli

    run = tmp_path / "run.jsonl"
    cli.main(["eval", "--per-subflow", "1", "--limit", "1", "--out", str(run)])
    code = json.loads(run.read_text(encoding="utf-8").splitlines()[0])["code"]
    assert code == cli._code_version()
    capsys.readouterr()
    cli.main(["report", str(run)])
    assert f"**Code tested:** {code}" in capsys.readouterr().out
