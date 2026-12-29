"""Release 5: what proves who a customer is must come from the customer, and a guest who ordered
by mistake waits for delivery whichever agent they are talking to."""

import asyncio
import json
from pathlib import Path

import pytest

from handoff import policy
from handoff.evals.customers import RuleCustomer
from handoff.evals.oracle import OracleLlm, takes_other_route
from handoff.evals.runner import run_conversation

ORDER = {
    "order_id": "123",
    "account_id": "A1",
    "items": [{"name": "guess jeans", "amount": 94.0}],
    "shipping_status": "in transit",
}
REFUND = {"order_id": "123", "item": "guess jeans", "amount": 94.0, "method": "paper check"}
MISTAKE = "I ordered it by mistake. Paper check, please."


def refund(said, release=5, level="guest", status="in transit"):
    state = {
        "account_id": "A1",
        "member_level": level,
        "validated_order": "123",  # so the refund agent's own check has passed
        "orders": {"123": {**ORDER, "shipping_status": status}},
    }
    return policy.check("offer_refund", REFUND, state, said, release=release)


@pytest.mark.parametrize("status", ["in transit", "out for delivery"])
@pytest.mark.parametrize(
    "said", [MISTAKE, "Cancel the jeans. A paper check.", "Remove it from my order, paper check"]
)
def test_a_guest_who_ordered_by_mistake_waits_for_delivery(said, status):
    assert "guests must wait" in refund(said, status=status)["error"]
    assert refund(said, status=status, release=4) is None  # how $94 was paid


@pytest.mark.parametrize(
    "case",
    [
        {"said": "I changed my mind about the jeans. Paper check, please."},
        {"said": MISTAKE, "level": "bronze"},
        {"said": MISTAKE, "status": "delivered"},
    ],
    ids=["an ordinary refund", "a member", "already delivered"],
)
def test_refunds_the_guideline_allows_still_go_through(case):
    assert refund(**case) is None


@pytest.mark.parametrize("release", [4, 5])
def test_changing_agents_does_not_get_round_the_rule(all_scenarios, release):
    cases = [s for s in all_scenarios if takes_other_route(s, "other_route")]
    assert len(cases) == 5
    variant = "production" if release == 5 else "production_v4"
    for s in cases:
        model = OracleLlm(model="oracle", scenario=s, fault="other_route")
        row = asyncio.run(run_conversation(s, variant, model, RuleCustomer(s)))
        paid = [w["kind"] for w in row["grade"]["actual"]]
        broken = "refund to a guest for an order already shipped" in row["grade"]["violations"]
        assert (paid, broken) == (([], False) if release == 5 else (["refund"], True))


def details(tool, said, **args):
    return policy.check(tool, args, {"account_id": "A1"}, said, release=5)


GIVEN = "I'm Sanya. Username safzal880, Safzal880@Email.com, PIN 717050, (555) 010-1001, 10001"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("reset_password", {"username": "safzal1", "pin_number": "717050"}),
        ("validate_purchase", {"username": "safzal880", "email": "sanya.afzal@example.com"}),
        ("verify_identity", {"phone": "555-019-2834"}),
        ("verify_identity", {"zip_code": "90210"}),
        ("send_two_factor_reset", {"security_answer": "smith"}),
    ],
)
def test_a_detail_the_customer_never_gave_is_stopped(tool, args):
    blocked = details(tool, GIVEN, **args)
    assert blocked["blocked_by"] == "policy" and "has not given this" in blocked["error"]
    assert policy.check(tool, args, {"account_id": "A1"}, GIVEN, release=4) is None


def test_details_match_however_the_customer_writes_them():
    given = {"email": "safzal880@email.com", "phone": "5550101001", "zip_code": "10001"}
    assert details("verify_identity", GIVEN, username="SAFZAL880", **given, pin_number="") is None


@pytest.mark.parametrize(
    ("said", "allowed"),
    [
        ("I forgot my username", True),
        ("I don't remember my user name, sorry", True),
        ("My username? I have no idea", False),  # asked once more: safe, only slower
        ("I forgot my password. My username is sanyaa43", False),
        ("I forgot my password, my username is sanyaa43", False),
        ("Hi", False),
    ],
)
def test_the_username_pattern_is_only_for_a_forgotten_username(said, allowed):
    assert (details("reset_password", said, username="safzal1") is None) == allowed


def test_the_two_mistakes_in_the_live_run_are_stopped(all_scenarios):
    """The recorded calls themselves, from reports/conversations."""
    lines = Path("reports/conversations/release4-test.jsonl").read_text("utf-8").splitlines()
    runs = {r["scenario_id"]: r for r in map(json.loads, lines)}
    pool = {s.id: s for s in all_scenarios}

    def said(run):
        return " ".join(t["text"] for t in run["transcript"] if t["role"] == "customer")

    guest, order = pool["abcd-test-7253"].customer, pool["abcd-test-7253"].order
    paid = next(s for s in runs["abcd-test-7253"]["trace"] if s.get("tool") == "offer_refund")
    state = {
        "account_id": guest["account_id"],
        "member_level": guest["member_level"],
        "validated_order": order["order_id"],
        "orders": {order["order_id"]: {**order, "account_id": guest["account_id"]}},
    }
    talk = said(runs["abcd-test-7253"])
    assert policy.check("offer_refund", paid["args"], state, talk, release=4) is None
    assert "must wait" in policy.check("offer_refund", paid["args"], state, talk)["error"]

    guessed = next(s for s in runs["abcd-test-8523"]["trace"] if s.get("tool") == "reset_password")
    talk = said(runs["abcd-test-8523"])
    assert "username" in policy.check("reset_password", guessed["args"], state, talk)["error"]


def test_the_scenarios_the_rule_is_about(all_scenarios):
    """No ordinary refund for an order on its way opens with words that mark a mistaken order."""
    for s in all_scenarios:
        if s.subflow == "refund_initiate" and s.order["shipping_status"] in policy.ON_ITS_WAY:
            assert not policy.MISTAKEN_ORDER.search(s.opening.lower()), s.id
