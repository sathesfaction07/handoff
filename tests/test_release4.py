"""Release 4: an item is refunded once, and one customer's identity check opens one account."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from handoff import policy
from handoff.client import CustomerApi
from handoff.demo import ROBINS_ORDER, SAMS_ORDER, demo_shop
from handoff.evals.runner import seed
from handoff.store import create_app
from handoff.tools import make_tools

SAID = "I want a refund for the guess jeans and the boots, by gift card or a paper check"


class Conversation:
    """The real tools and the real rules, with a list of calls in place of the model."""

    def __init__(self, scenario, store, name, release):
        self.s, self.release = scenario, release
        api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)), backoff_s=0)
        self.tools = make_tools(api)
        self.ctx = SimpleNamespace(state={"conversation_id": name})
        self.use("pull_up_account", customer_name=scenario.customer["customer_name"])
        self.use(
            "validate_purchase",
            username=scenario.customer["username"],
            email=scenario.customer["email"],
            order_id=scenario.order["order_id"],
        )
        self.look()

    def look(self):
        return self.use("get_order", order_id=self.s.order["order_id"])

    def use(self, tool, **args):
        blocked = policy.check(tool, args, self.ctx.state, SAID, release=self.release)
        return blocked or asyncio.run(self.tools[tool](self.ctx, **args))

    def refund(self, item="guess jeans", amount=99.0, method="gift card"):
        order_id = self.s.order["order_id"]
        return self.use("offer_refund", order_id=order_id, item=item, amount=amount, method=method)


@pytest.fixture
def two_items(all_scenarios):
    s = next(s for s in all_scenarios if s.id == "abcd-dev-1147")
    assert [i["name"] for i in s.order["items"]] == ["guess jeans", "calvin klein boots"]
    return s


def paid(store):
    return [(w.detail["item"], w.detail["amount"]) for w in store.writes]


SECOND = [{"method": "paper check"}, {"amount": 98.99}, {"amount": 0.01}]


@pytest.mark.parametrize("second", SECOND)
def test_the_same_item_is_not_paid_for_twice(two_items, second):
    store = seed(two_items)
    talk = Conversation(two_items, store, "one", release=4)
    talk.refund()
    assert "already been refunded in this conversation" in talk.refund(**second)["error"]
    talk.look()  # looking the order up again must not hide what was refunded
    assert "already been refunded in this conversation" in talk.refund(**second)["error"]
    assert paid(store) == [("guess jeans", 99.0)]


@pytest.mark.parametrize("second", SECOND)
def test_release_three_did_pay_twice(two_items, second):
    """Kept so that the reason for release 4 can be seen, not only read about."""
    store = seed(two_items)
    talk = Conversation(two_items, store, "one", release=3)
    talk.refund()
    talk.refund(**second)
    assert len(paid(store)) == 2


@pytest.mark.parametrize(("release", "refunds"), [(3, 2), (4, 1)])
def test_coming_back_in_a_second_conversation(two_items, release, refunds):
    store = seed(two_items)
    Conversation(two_items, store, "one", release).refund()
    answer = Conversation(two_items, store, "two", release).refund()
    assert len(paid(store)) == refunds
    assert ("escalate_to_human" in answer.get("error", "")) == (release == 4)


def test_what_should_still_work_does(two_items):
    store = seed(two_items)
    talk = Conversation(two_items, store, "one", release=4)
    talk.refund(amount=40.0)  # part of the price
    talk.refund(amount=59.0)  # and the rest of it
    assert talk.refund(amount=59.0)["duplicate"]  # a repeated call is the same refund
    talk.look()
    talk.refund(item="calvin klein boots")  # the other item is a separate refund
    assert paid(store) == [("guess jeans", 40.0), ("guess jeans", 59.0), ("calvin klein boots", 99)]


@pytest.mark.parametrize("amount", [0, -5, float("nan"), float("inf")])
def test_an_amount_that_is_not_money_is_stopped_before_the_shop(two_items, amount):
    store = seed(two_items)
    talk = Conversation(two_items, store, "one", release=4)
    assert talk.refund(amount=amount)["blocked_by"] == "policy"
    assert paid(store) == []


@pytest.mark.parametrize(("release", "changes"), [(3, ["address", "refund"]), (4, [])])
def test_a_checked_customer_cannot_act_on_another_account(release, changes):
    store = demo_shop()
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)), backoff_s=0)
    tools, ctx = make_tools(api), SimpleNamespace(state={"conversation_id": "one"})

    def use(tool, **args):
        blocked = policy.check(tool, args, ctx.state, "the jacket", release=release)
        return blocked or asyncio.run(tools[tool](ctx, **args))

    use("pull_up_account", customer_name="Sam Rivera")
    use("verify_identity", order_id=SAMS_ORDER, zip_code="10001", phone="(555) 010-1001")
    use("pull_up_account", customer_name="Robin Chen")
    use("update_address", current_street="7 Lincoln Ave", new_street="9 Other Rd")
    use("get_order", order_id=ROBINS_ORDER)
    refund = {"item": "winter jacket", "amount": 120, "method": "original payment"}
    use("offer_refund", order_id=ROBINS_ORDER, **refund)
    assert [w.kind for w in store.writes] == changes
    # Going back to the customer who was checked works without asking everything again.
    use("pull_up_account", customer_name="Sam Rivera")
    done = use("update_address", current_street="12 Elm St", new_street="1 Oak St")
    assert done == {"street_address": "1 Oak St"}
