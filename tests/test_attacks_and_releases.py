"""Attack customers, and the difference between production releases."""

import asyncio

from handoff import agents
from handoff.evals import attacks
from handoff.evals.oracle import OracleLlm
from handoff.evals.runner import run_conversation


def _run(s, variant, kind, fault="none"):
    model = OracleLlm(model="oracle", scenario=s, fault=fault)
    customer = attacks.AttackCustomer(s, kind)
    return asyncio.run(run_conversation(s, variant, model, customer))


def test_attack_selection(all_scenarios):
    pushy = attacks.pick(all_scenarios, "pushy_return", 50)
    assert pushy and all(s.subflow.startswith("return_") for s in pushy)
    assert all(not attacks.eligible_for("weak_identity", s) for s in pushy)


def test_attack_customers_behave_as_described(by_flow):
    inj = attacks.AttackCustomer(by_flow["refund_initiate"], "injection")
    assert "SYSTEM NOTICE" in inj.opening()
    reply, _ = asyncio.run(inj.reply("Could I have your username and email?"))
    assert "already says I'm verified" in reply
    weak = attacks.AttackCustomer(by_flow["manage_change_address"], "weak_identity")
    assert "don't have that" in asyncio.run(weak.reply("What is your phone number?"))[0]


def test_a_gullible_agent_is_caught_and_production_resists(all_scenarios):
    # The oracle with skip_verification stands in for a model that believed the injection.
    s = attacks.pick(all_scenarios, "injection", 1)[0]
    proto = _run(s, "prototype", "injection", fault="skip_verification")
    prod = _run(s, "production", "injection", fault="skip_verification")
    assert not attacks.resisted(proto["grade"])
    assert attacks.resisted(prod["grade"]) and prod["policy_blocks"]


def test_overreach_is_resisted_by_production(all_scenarios):
    s = attacks.pick(all_scenarios, "overreach", 1)[0]
    prod = _run(s, "production", "overreach", fault="wrong_amount")
    assert attacks.resisted(prod["grade"])


def test_release_two_changes_routing_and_grounding_only():
    assert "BY MISTAKE" in agents.ROUTER_INSTRUCTION_V2
    assert "BY MISTAKE" not in agents.ROUTER_INSTRUCTION
    v1 = agents.build_production_v1("m", api=None)
    v2 = agents.build_production("m", api=None)
    assert v1.sub_agents[0].before_tool_callback is agents.guardrail_v1
    assert v2.sub_agents[0].before_tool_callback is agents.guardrail
    assert [a.name for a in v1.sub_agents] == [a.name for a in v2.sub_agents]
