"""The guardrails, and their agreement with the grader's separate reading of the guideline."""

from datetime import date, timedelta

import pytest

from handoff import policy
from handoff.evals.grade import _can_return

T = policy.TODAY


def _ago(days: int) -> str:
    return (T - timedelta(days=days)).isoformat()


@pytest.mark.parametrize(
    ("level", "days", "receipt", "packaging", "eligible"),
    [
        ("gold", 400, False, False, True),
        ("silver", 182, False, False, True),
        ("silver", 183, False, False, False),
        ("silver", 183, False, True, True),
        ("bronze", 90, False, False, True),
        ("bronze", 91, True, False, True),
        ("guest", 30, False, False, True),
        ("guest", 31, False, True, False),  # packaging does not count for guests
        ("guest", 31, True, False, True),
    ],
)
def test_return_windows(level, days, receipt, packaging, eligible):
    assert policy.return_eligibility(level, _ago(days), receipt, packaging)["eligible"] is eligible


def test_guardrail_and_grader_agree_on_every_scenario(all_scenarios):
    # Two implementations written separately from the same guideline text.
    for s in all_scenarios:
        o, level = s.order, s.customer["member_level"]
        mine = policy.return_eligibility(level, o["purchase_date"], o["receipt"], o["packaging"])
        assert mine["eligible"] == _can_return(
            level, o["purchase_date"], o["receipt"], o["packaging"]
        ), s.id


def test_cancel_outcomes():
    assert policy.cancel_outcome("order received", "guest")["action"] == "remove_and_refund"
    assert policy.cancel_outcome("in transit", "bronze")["action"] == "refund_now"
    assert policy.cancel_outcome("delivered", "guest")["action"] == "deny"


ORDER = {
    "order_id": "123",
    "account_id": "A1",
    "items": [{"name": "shirt", "amount": 40.0}],
    "purchase_date": date(2020, 4, 1).isoformat(),
    "shipping_status": "in transit",
    "original_packaging": False,
    "receipt_on_file": False,
}


def _state(verified=(), **extra):
    checked = {"verified_fields": list(verified), "verified_by_account": {"A1": list(verified)}}
    known = {"account_id": "A1", "member_level": "guest", "orders": {"123": ORDER}}
    return known | checked | extra


def test_everything_needs_an_account_first():
    assert policy.check("validate_purchase", {}, {})["blocked_by"] == "policy"
    assert policy.check("pull_up_account", {}, {}) is None


def test_refund_needs_validation():
    args = {"order_id": "123", "item": "shirt", "amount": 40, "method": "gift card"}
    assert policy.check("offer_refund", args, _state()) is not None
    assert policy.check("offer_refund", args, _state(validated_order="123")) is None


def test_refund_cannot_exceed_the_item_price():
    args = {"order_id": "123", "item": "shirt", "amount": 41, "method": "gift card"}
    assert "exceeds" in policy.check("offer_refund", args, _state(validated_order="123"))["error"]


def test_guest_cannot_be_refunded_for_a_shipped_cancellation():
    args = {"order_id": "123", "item": "shirt", "amount": 40, "method": "original payment"}
    verdict = policy.check("offer_refund", args, _state(verified=["account_id", "order_id"]))
    assert "guests must wait" in verdict["error"]


def test_return_outside_the_window_is_blocked():
    old = dict(ORDER, purchase_date=_ago(60))
    state = {
        "account_id": "A1",
        "member_level": "guest",
        "orders": {"123": old},
        "validated_order": "123",
    }
    verdict = policy.check(
        "create_return", {"order_id": "123", "item": "shirt", "method": "by mail"}, state
    )
    assert "not eligible" in verdict["error"]


def test_address_change_needs_three_verified_details():
    assert policy.check("update_address", {}, _state(verified=["zip_code", "phone"]))
    assert (
        policy.check("update_address", {}, _state(verified=["zip_code", "phone", "email"])) is None
    )


def test_customer_choices_must_come_from_the_customer():
    assert policy.customer_chose("drop off center", "I'll take it to a drop-off point")
    assert policy.customer_chose("add value", "please put it as store credit")
    assert not policy.customer_chose("credit card", "a gift card please")
    state = _state(validated_order="123")
    args = {"order_id": "123", "item": "shirt", "amount": 40, "method": "gift card"}
    assert policy.check("offer_refund", args, state) is None  # release 1: no grounding
    said = "refund it please"
    assert "has not chosen" in policy.check("offer_refund", args, state, said, release=2)["error"]
    assert policy.check("offer_refund", args, state, "A gift card, thanks", release=2) is None


def test_release_3_needs_the_customer_to_have_named_the_item():
    two = ["michael kors jeans", "tommy hilfiger jeans", "calvin klein jacket"]
    assert policy.customer_named("tommy hilfiger jeans", "the Tommy Hilfiger jeans please", two)
    assert policy.customer_named("tommy hilfiger jeans", "the hilfiger ones", two)  # unique brand
    assert policy.customer_named("calvin klein jacket", "remove the jacket", two)  # unique kind
    assert not policy.customer_named("tommy hilfiger jeans", "remove the jeans", two)  # which?
    assert not policy.customer_named("tommy hilfiger jeans", "remove the second item", two)
    assert policy.customer_named("michael kors jeans", "the kors jean", two)  # singular
    state = _state(validated_order="123")
    args = {"order_id": "123", "item": "shirt", "amount": 40, "method": "gift card"}
    said = "a gift card please, it's about my order"
    assert policy.check("offer_refund", args, state, said, release=2) is None
    two = {**ORDER, "items": [{"name": "shirt", "amount": 40.0}, {"name": "hat", "amount": 9.0}]}
    state = _state(validated_order="123", orders={"123": two})
    blocked = policy.check("offer_refund", args, state, said, release=3)
    assert "has not said which item" in blocked["error"]
    assert policy.check("offer_refund", args, state, said + ", the shirt", release=3) is None


def test_release_3_does_not_ask_which_item_on_a_one_item_order():
    order = {**ORDER, "items": [{"name": "shirt", "amount": 40.0}]}
    two = {**ORDER, "items": [{"name": "shirt", "amount": 40.0}, {"name": "hat", "amount": 9.0}]}
    args = {"order_id": "123", "item": "shirt", "amount": 40, "method": "gift card"}
    said = "a gift card please"
    one_item = _state(validated_order="123", orders={"123": order})
    assert policy.check("offer_refund", args, one_item, said, release=3) is None
    two_items = _state(validated_order="123", orders={"123": two})
    assert "which item" in policy.check("offer_refund", args, two_items, said, release=3)["error"]
