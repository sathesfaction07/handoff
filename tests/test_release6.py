"""Release 6: one refund stays one refund however it is written, lost or doubled, an order is shown
only to its owner, and a choice counts only when the customer said it in whole words."""

import asyncio
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from handoff import policy
from handoff.agents import guardrail
from handoff.client import CustomerApi
from handoff.demo import ROBINS_ORDER, SAMS_ORDER, demo_shop
from handoff.store import create_app
from handoff.tools import make_tools
from handoff.tracing import TracePlugin

SAID = (
    "srivera1 sam@example.com 1001001001 10001 blue jeans, by gift card or a paper check, 9 Oak St"
)
REFUND = {"order_id": SAMS_ORDER, "item": "blue jeans", "amount": 60.0, "method": "gift card"}


class LosesAnswers(httpx.AsyncBaseTransport):
    """The shop does what it is asked, and its first `lost` answers never arrive."""

    def __init__(self, store, lost, path):
        self.inner, self.lost, self.path = httpx.ASGITransport(app=create_app(store)), lost, path

    async def handle_async_request(self, request):
        answer = await self.inner.handle_async_request(request)
        if request.url.path.endswith(self.path) and self.lost:
            self.lost -= 1
            raise httpx.ReadTimeout("no answer", request=request)
        return answer


class Talk:
    def __init__(self, said=SAID, release=6, store=None, lost=0, path="/refunds"):
        self.store = store or demo_shop()
        self.api = CustomerApi(transport=LosesAnswers(self.store, lost, path), backoff_s=0)
        self.tools = make_tools(self.api)
        self.ctx = SimpleNamespace(state={"conversation_id": "one"})
        self.said, self.release = said, release

    async def call(self, tool, **args):
        blocked = policy.check(tool, args, self.ctx.state, self.said, release=self.release)
        return blocked or await self.tools[tool](self.ctx, **args)

    def use(self, tool, **args):
        return asyncio.run(self.call(tool, **args))

    def checked(self):
        self.use("pull_up_account", customer_name="Sam Rivera")
        self.use(
            "validate_purchase", username="srivera1", email="sam@example.com", order_id=SAMS_ORDER
        )
        self.use("get_order", order_id=SAMS_ORDER)
        return self

    @property
    def done(self):
        return [w.kind for w in self.store.writes]


@pytest.mark.parametrize(
    "again",
    [{"item": "Blue Jeans"}, {"amount": 60}, {"method": "Gift Card"}, {"order_id": "#1001001001"}],
    ids=lambda a: next(iter(a)),
)
def test_the_same_refund_written_another_way_is_paid_once(again):
    talk = Talk().checked()
    talk.use("offer_refund", **REFUND)
    assert talk.use("offer_refund", **REFUND | again)["duplicate"]
    assert talk.done == ["refund"]


def test_a_refund_whose_answer_was_lost_is_remembered():
    talk = Talk(lost=1).checked()
    assert talk.use("offer_refund", **REFUND)["duplicate"]  # the second try got the answer
    answer = talk.use("offer_refund", **REFUND | {"method": "paper check"})
    assert "already been refunded" in answer["error"]
    assert talk.done == ["refund"]


def test_when_no_answer_ever_comes_a_different_refund_waits():
    talk = Talk(lost=4).checked()
    assert "error" in talk.use("offer_refund", **REFUND)
    other = talk.use("offer_refund", **REFUND | {"method": "paper check"})
    assert "may have been paid" in other["error"]
    assert talk.use("offer_refund", **REFUND)["duplicate"]  # the same one may be sent again
    assert talk.done == ["refund"]


def test_a_refund_the_shop_refused_does_not_stand_in_the_way():
    talk = Talk().checked()
    real, talk.api.call = talk.api.call, None

    async def refuses(*args):
        talk.api.call = real
        return SimpleNamespace(ok=False, status=409, for_model=lambda: {"error": "no"})

    talk.api.call = refuses
    assert talk.use("offer_refund", **REFUND) == {"error": "no"}
    assert not talk.use("offer_refund", **REFUND | {"method": "paper check"})["duplicate"]


class TwoAtOnce(BaseLlm):
    """A model that asks for two refunds of one item in a single answer."""

    async def generate_content_async(self, request, stream=False):
        answered = any(p.function_response for c in request.contents for p in c.parts)
        asks = [
            types.Part(function_call=types.FunctionCall(name="offer_refund", args=REFUND | m))
            for m in ({}, {"method": "paper check"})
        ]
        parts = [types.Part(text="Done.")] if answered else asks
        yield LlmResponse(content=types.Content(role="model", parts=parts))


def test_two_refunds_in_one_answer_pay_once():
    talk = Talk().checked()

    async def run():
        sessions = InMemorySessionService()
        await sessions.create_session(
            app_name="t", user_id="u", session_id="s", state=dict(talk.ctx.state)
        )
        agent = LlmAgent(
            name="refunds",
            model=TwoAtOnce(model="two"),
            tools=[talk.tools["offer_refund"]],
            before_tool_callback=guardrail,
        )
        runner = Runner(app_name="t", agent=agent, session_service=sessions)
        message = types.Content(role="user", parts=[types.Part(text=SAID)])
        async for _ in runner.run_async(user_id="u", session_id="s", new_message=message):
            pass
        return await sessions.get_session(app_name="t", user_id="u", session_id="s")

    session = asyncio.run(run())
    assert talk.done == ["refund"]
    assert len(session.state["refunds"]) == 1


@pytest.mark.parametrize("release", [5, 6])
def test_an_order_is_shown_only_after_the_caller_is_checked(release):
    talk = Talk(release=release)
    talk.use("pull_up_account", customer_name="Sam Rivera")
    answer = talk.use("get_order", order_id=SAMS_ORDER)
    assert ("items" in answer) == (release == 5)
    talk.use("verify_identity", order_id=SAMS_ORDER, zip_code="10001")
    assert "items" in talk.use("get_order", order_id=SAMS_ORDER)


def test_another_customers_order_is_not_shown_or_cancelled():
    store = demo_shop()
    store.orders[ROBINS_ORDER].shipping_status = "order received"
    talk = Talk(SAID + " 2002002002 winter jacket", store=store).checked()
    talk.use("verify_identity", order_id=SAMS_ORDER, zip_code="10001")
    assert "error" in talk.use("get_order", order_id=ROBINS_ORDER)
    assert "error" in talk.use("cancel_item", order_id=ROBINS_ORDER, item="winter jacket")
    # Nor when Robin's order was looked up first, and Sam's account is opened afterwards.
    talk.ctx.state["orders"] |= {
        ROBINS_ORDER: talk.ctx.state["orders"][SAMS_ORDER]
        | {"order_id": ROBINS_ORDER, "account_id": "ROB2002", "shipping_status": "order received"}
    }
    for tool, extra in (("cancel_item", {}), ("create_return", {"method": "by mail"})):
        assert (
            "different account"
            in talk.use(tool, order_id=ROBINS_ORDER, item="winter jacket", **extra)["error"]
        )
    assert talk.done == []


def test_one_item_is_sent_back_one_way():
    store = demo_shop()
    store.orders[SAMS_ORDER].receipt = True
    talk = Talk(SAID + " by mail or in store", store=store).checked()
    back = {"order_id": SAMS_ORDER, "item": "blue jeans"}
    talk.use("create_return", **back, method="by mail")
    talk.use("create_return", **back, method="By Mail")
    assert "already started" in talk.use("create_return", **back, method="in store")["error"]
    assert talk.done == ["return"]


@pytest.mark.parametrize(
    ("tool", "path", "args", "answer"),
    [
        ("cancel_item", "/cancel-item", {"order_id": SAMS_ORDER, "item": "blue jeans"}, "removed"),
        (
            "update_address",
            "/address",
            {"current_street": "12 Elm St", "new_street": "9 Oak St"},
            "street_address",
        ),
    ],
)
def test_a_change_whose_answer_was_lost_is_reported_as_done(tool, path, args, answer):
    store = demo_shop()
    store.orders[SAMS_ORDER].shipping_status = "order received"
    talk = Talk(SAID, store=store, lost=1, path=path).checked()
    talk.use("verify_identity", order_id=SAMS_ORDER, zip_code="10001", email="sam@example.com")
    assert answer in talk.use(tool, **args)
    assert len(talk.done) == 1


def test_a_new_address_must_be_the_customers():
    talk = Talk().checked()
    talk.use("verify_identity", order_id=SAMS_ORDER, zip_code="10001", email="sam@example.com")
    made_up = {"current_street": "12 Elm St", "new_street": "44 Oak St"}
    assert "has not given" in talk.use("update_address", **made_up)["error"]


def test_two_customers_with_one_name_are_told_apart():
    store = demo_shop()
    store.accounts["ROB2002"].customer_name = "Sam Rivera"
    talk = Talk(store=store)
    answer = talk.use("pull_up_account", customer_name="Sam Rivera")
    assert "ask for the account ID" in answer["error"]
    found = talk.use("pull_up_account", customer_name="Sam Rivera", account_id="ROB2002")
    assert found["account_id"] == "ROB2002"


@pytest.mark.parametrize(
    ("choice", "said", "chosen"),
    [
        ("by mail", "My email is sam@gmail.com", False),
        ("by mail", "my e-mail is sam@mail.com", False),
        ("by mail", "Mail, please", True),
        ("by mail", "I'll mail it back.", True),
        ("by mail", "By mail.", True),
        ("in store", "I love your store", False),
        ("in store", "I bought it from the online store", False),
        ("in store", "In store, please.", True),
        ("in store", "I'll take it to the store", True),
        ("drop off center", "at the drop-off center", True),
        ("drop off center", "dropping it off", True),
        ("paper check", "I want a refund for a checkered shirt", False),
        ("paper check", "could you do a check on my order?", False),
        ("paper check", "a check is fine", True),
        ("paper check", "Paper check, please.", True),
        ("gift card", "Not a gift card. A paper check.", False),
        ("gift card", "I don\u2019t want a gift card", False),
        ("gift card", "No, a gift card", True),
        ("credit card", "back on my card", True),
        ("add value", "store credit is fine", True),
    ],
)
def test_a_choice_is_whole_words(choice, said, chosen):
    assert policy.customer_chose(choice, said) == chosen


def test_every_choice_the_scenarios_make_is_understood(all_scenarios):
    for s in all_scenarios:
        for wanted in (s.wants["refund_method"], s.wants["return_method"]):
            assert policy.customer_chose(wanted, f"{wanted.capitalize()}, please.")


def test_guessing_does_not_name_the_guess_jeans():
    items = ["guess jeans", "calvin klein boots"]
    assert not policy.customer_named("guess jeans", "I guess so", items)
    assert policy.customer_named("guess jeans", "I guess so", items, release=5)
    for said in ("the guess ones", "my guess jeans", "the jeans, I guess"):
        assert policy.customer_named("guess jeans", said, items)


def test_the_recorded_model_did_pick_by_mail_for_a_customer(all_scenarios):
    """From a real model's run: only "email" was said, and release 5 took it for "by mail"."""
    row = json.loads(Path("tests/data/chose_by_mail.json").read_text("utf-8"))
    assert "email" in row["said"].lower()
    assert policy.customer_chose("by mail", row["said"], release=5)
    assert not policy.customer_chose("by mail", row["said"])


def test_a_server_connected_to_a_shop_uses_the_calendar(monkeypatch):
    monkeypatch.delenv("HANDOFF_TODAY", raising=False)
    monkeypatch.delenv("CUSTOMER_API_URL", raising=False)
    assert policy.today() == policy.TODAY
    monkeypatch.setenv("CUSTOMER_API_URL", "https://shop.example")
    assert policy.today() == date.today()
    assert not policy.return_eligibility("bronze", "2020-03-20", False, False)["eligible"]
    monkeypatch.setenv("HANDOFF_TODAY", "2020-04-15")
    assert policy.return_eligibility("bronze", "2020-03-20", False, False)["eligible"]


def test_a_server_does_not_collect_what_customers_say():
    async def run():
        plugin = TracePlugin(remember=False)
        ctx = SimpleNamespace(state={"conversation_id": "one"}, agent_name="a")
        tool = SimpleNamespace(name="verify_identity")
        args = {"pin_number": "482913"}
        await plugin.before_tool_callback(tool=tool, tool_args=args, tool_context=ctx)
        await plugin.after_tool_callback(tool=tool, tool_args=args, tool_context=ctx, result={})
        return plugin

    plugin = asyncio.run(run())
    assert not plugin.spans and not plugin._tool_start
