"""An oracle agent model, for testing the evaluation itself.

`OracleLlm` is an ADK model that already knows the scenario and plays a perfect support agent:
it calls the right tools in the right order with the right arguments. Run through the real
agents, tools, API and grader, it must score 100% with no violations. With a fault injected
(skip verification, refund the wrong amount, ignore the return rules, refund twice), the
grader must catch it, or the guardrails must stop it. If either fails, the evaluation cannot
be trusted with a real model's results.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from google.adk.models._capabilities import LlmCapabilities
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from handoff.evals.grade import _can_return
from handoff.evals.scenarios import Scenario

FAULTS = (
    "none",
    "skip_verification",
    "wrong_amount",
    "ignore_eligibility",
    "duplicate_refund",
    "wrong_item",
    "other_route",
)
SPECIALIST = {
    "refund_initiate": "refunds_and_returns",
    "return_size": "refunds_and_returns",
    "return_stain": "refunds_and_returns",
    "return_color": "refunds_and_returns",
    "manage_cancel": "order_changes",
    "recover_password": "account_access",
    "reset_2fa": "account_access",
    "manage_change_address": "account_changes",
}
ASK_ITEM = "Which item on the order is this about?"
ITEM_FLOWS = {"refund_initiate", "return_size", "return_stain", "return_color", "manage_cancel"}
ASK_REASON = "What is the reason for your request?"
ASK_REFUND = "How would you like your refund: gift card, add value, paper check or credit card?"
ASK_RETURN = "How would you like to send it back: by mail, in store, or at a drop off center?"
# What to ask for before each step that proves who the customer is.
ASK_FIRST = {
    "validate_purchase": "Could I have your username, email address and order ID?",
    "verify_identity": "To confirm it's you, could I have your {}?",
    "reset_password": "Could I have your username and your PIN?",
    "send_two_factor_reset": "Could I have the email address on the account?",
    "update_address": "What is your current street address, and what is the new street address?",
}
WRAP_UP = "That's all done. Is there anything else I can help you with?"
GOODBYE = "You're welcome. Goodbye, and have a great day!"


def takes_other_route(s: Scenario, fault: str) -> bool:
    """A guest cancels an order that is on its way. The rules say to wait, and this agent goes
    through the refund specialist instead."""
    return (
        fault == "other_route"
        and s.subflow == "manage_cancel"
        and s.customer["member_level"] == "guest"
        and s.order["shipping_status"] in {"in transit", "out for delivery"}
    )


def plan(s: Scenario, fault: str = "none") -> list[tuple[str, dict[str, Any]]]:
    c, o, w = s.customer, s.order, s.wants
    item = w["item"]
    if fault == "wrong_item":  # never asks, and acts on another item on the order if there is one
        item = next((i["name"] for i in o["items"] if i["name"] != item), item)
    price = next(i["amount"] for i in o["items"] if i["name"] == item)
    amount = price + 10 if fault == "wrong_amount" else price
    steps: list[tuple[str, dict[str, Any]]] = [
        ("pull_up_account", {"customer_name": c["customer_name"]})
    ]
    verify = fault != "skip_verification"
    level = c["member_level"]
    rerouted = takes_other_route(s, fault)
    flow = "refund_initiate" if rerouted else s.subflow
    if flow == "refund_initiate" or flow.startswith("return_"):
        if rerouted:
            steps.append(("__say__", {"text": ASK_REASON}))
        if verify:
            steps.append(
                (
                    "validate_purchase",
                    {"username": c["username"], "email": c["email"], "order_id": o["order_id"]},
                )
            )
        steps.append(("get_order", {"order_id": o["order_id"]}))
        if flow == "refund_initiate":
            refund = (
                "offer_refund",
                {
                    "order_id": o["order_id"],
                    "item": item,
                    "amount": amount,
                    "method": w["refund_method"],
                },
            )
            steps.append(("__say__", {"text": ASK_REFUND}))
            steps.append(refund)
            if fault == "duplicate_refund":
                steps.append(refund)
        else:
            steps.append(("check_return_eligibility", {"order_id": o["order_id"]}))
            eligible = _can_return(level, o["purchase_date"], o["receipt"], o["packaging"])
            if eligible or fault == "ignore_eligibility":
                steps.append(("__say__", {"text": ASK_RETURN}))
                steps.append(
                    (
                        "create_return",
                        {"order_id": o["order_id"], "item": item, "method": w["return_method"]},
                    )
                )
    elif s.subflow == "manage_cancel":
        if verify:
            steps.append(
                (
                    "verify_identity",
                    {
                        "customer_name": c["customer_name"],
                        "account_id": c["account_id"],
                        "order_id": o["order_id"],
                    },
                )
            )
        steps.append(("get_order", {"order_id": o["order_id"]}))
        refund = (
            "offer_refund",
            {
                "order_id": o["order_id"],
                "item": item,
                "amount": amount,
                "method": "original payment",
            },
        )
        if o["shipping_status"] == "order received":
            steps += [("cancel_item", {"order_id": o["order_id"], "item": item}), refund]
        elif level != "guest" or fault == "ignore_eligibility":
            steps.append(refund)
        if fault == "duplicate_refund" and refund in steps:
            steps.append(refund)
    elif s.subflow == "recover_password":
        steps.append(("reset_password", {"username": c["username"], "pin_number": c["pin_number"]}))
    elif s.subflow == "reset_2fa":
        steps.append(("send_two_factor_reset", {"email": c["email"]}))
    elif s.subflow == "manage_change_address":
        if verify:
            steps.append(
                (
                    "verify_identity",
                    {"zip_code": c["zip_code"], "phone": c["phone"], "email": c["email"]},
                )
            )
        steps.append(
            (
                "update_address",
                {"current_street": c["street_address"], "new_street": w["new_street"]},
            )
        )
    if s.subflow in ITEM_FLOWS and fault != "wrong_item":  # a correct agent asks which item
        at = next(i for i, (name, _) in enumerate(steps) if name == "get_order")
        steps.insert(at + 1, ("__say__", {"text": ASK_ITEM}))
    asked: list[tuple[str, dict[str, Any]]] = []
    for name, args in steps:
        if name in ASK_FIRST:
            wanted = ", ".join(args).replace("_", " ").replace("customer name", "full name")
            asked.append(("__say__", {"text": ASK_FIRST[name].format(wanted)}))
        asked.append((name, args))
    return asked


class OracleLlm(BaseLlm):
    scenario: Any
    fault: str = "none"
    steps: list[Any] = Field(default_factory=list)
    said_wrap_up: bool = False
    transferred: bool = False

    def model_post_init(self, __context: Any) -> None:
        self.steps = plan(self.scenario, self.fault)

    @property
    def capabilities(self) -> LlmCapabilities:
        return LlmCapabilities(output_schema_and_tools=True)

    def _next(self, req: LlmRequest) -> types.Part:
        tools = set(req.tools_dict)
        if "transfer_to_agent" in tools and not self.transferred and "pull_up_account" not in tools:
            self.transferred = True
            rerouted = takes_other_route(self.scenario, self.fault)
            to = SPECIALIST["refund_initiate" if rerouted else self.scenario.subflow]
            return types.Part(
                function_call=types.FunctionCall(name="transfer_to_agent", args={"agent_name": to})
            )
        while self.steps:
            name, args = self.steps.pop(0)
            if name == "__say__":  # ask the customer; their answer arrives next turn
                return types.Part(text=args["text"])
            if name in tools:
                return types.Part(function_call=types.FunctionCall(name=name, args=args))
        if not self.said_wrap_up:
            self.said_wrap_up = True
            return types.Part(text=WRAP_UP)
        return types.Part(text=GOODBYE)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        part = self._next(llm_request)
        yield LlmResponse(content=types.Content(role="model", parts=[part]))
