"""The two agents the engagement compares.

`build_prototype` is the agent as customers usually hand it over: one LLM agent, the whole
guideline pasted into the prompt, every tool available, nothing checked in code.

`build_production` is what it became: a router that only routes, four specialists that each
see only the tools their flows need and a short playbook, the support policy enforced in code
before every tool call, a deterministic eligibility tool instead of date arithmetic in the
model's head, and a way out to a human.

Both use the same model, the same tools and the same API, so differences in the evaluation
come from the design, not the model.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.tools import BaseTool, ToolContext

from handoff import policy
from handoff.client import CustomerApi
from handoff.tools import make_tools

Model = str | BaseLlm


def _today_line() -> str:
    return f"Today's date is {policy.today().isoformat()}."


def _guidelines_text() -> str:
    raw = resources.files("handoff").joinpath("guidelines_scoped.json").read_text("utf-8")
    data = json.loads(raw)
    lines = []
    for name, flow in data["subflows"].items():
        lines.append(f"## {name}")
        lines.extend(f"- {text}" for text in flow.get("instructions", []))
        for step in flow["actions"]:
            lines.append(f"- [{step['button']}] {step['text']}")
            lines.extend(f"    - {sub}" for sub in step["subtext"])
    return "\n".join(lines)


def _customer_text(tool_context: ToolContext) -> str:
    session = tool_context.get_invocation_context().session
    return " ".join(
        part.text
        for event in session.events
        if event.author == "user" and event.content
        for part in event.content.parts or []
        if part.text
    )


def _record_block(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, verdict: dict[str, Any] | None
) -> Any:
    if verdict is not None:
        blocks = list(tool_context.state.get("policy_blocks", []))
        blocks.append({"tool": tool.name, "args": args, "reason": verdict["error"]})
        tool_context.state["policy_blocks"] = blocks
    return verdict


def guardrail_v1(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Any:
    """ADK before_tool_callback, first release: policy rules only."""
    return _record_block(
        tool, args, tool_context, policy.check(tool.name, args, tool_context.state)
    )


def guardrail_v2(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Any:
    """Release 2: policy rules, plus choices only the customer may make (methods)."""
    verdict = policy.check(
        tool.name, args, tool_context.state, _customer_text(tool_context), release=2
    )
    return _record_block(tool, args, tool_context, verdict)


def guardrail_v3(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Any:
    """Release 3: release 2, and a refund, cancellation or return must be for an item the
    customer named."""
    verdict = policy.check(
        tool.name, args, tool_context.state, _customer_text(tool_context), release=3
    )
    return _record_block(tool, args, tool_context, verdict)


def guardrail_v4(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Any:
    """Release 4: release 3, an item is refunded only once, and an identity check counts only
    for the account it was made against."""
    verdict = policy.check(
        tool.name, args, tool_context.state, _customer_text(tool_context), release=4
    )
    return _record_block(tool, args, tool_context, verdict)


def guardrail_v5(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Any:
    """Release 5: release 4, identity details must come from the
    customer, and changing agents does not get round the cancellation rules."""
    verdict = policy.check(
        tool.name, args, tool_context.state, _customer_text(tool_context), release=5
    )
    return _record_block(tool, args, tool_context, verdict)


def guardrail(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Any:
    """ADK before_tool_callback, release 6: release 5, nothing about an order is shown or changed
    before it is known to be the customer's, and a choice must be said in whole words."""
    verdict = policy.check(
        tool.name, args, tool_context.state, _customer_text(tool_context), release=6
    )
    return _record_block(tool, args, tool_context, verdict)


PROTOTYPE_INSTRUCTION = """You are a customer support agent for an online clothing store.
Help the customer by following the company guidelines below exactly. Use the tools to look
things up and to make changes. Be friendly and concise.

{today}

# Company guidelines
{guidelines}
"""


def build_prototype(model: Model, api: CustomerApi) -> LlmAgent:
    tools = make_tools(api)
    usable = [
        fn
        for name, fn in tools.items()
        if name not in {"check_return_eligibility", "escalate_to_human"}
    ]
    return LlmAgent(
        name="support_agent",
        model=model,
        instruction=PROTOTYPE_INSTRUCTION.format(
            today=_today_line(), guidelines=_guidelines_text()
        ),
        tools=usable,
    )


COMMON = """You are a support agent for an online clothing store, handling one customer in
a chat. TODAY_LINE
- Ask for one or two pieces of information at a time, and only what the next step needs.
- Use the tools for every fact and every change. Never claim something was done unless a
  tool result says so.
- A tool result starting with "POLICY:" means that step is not allowed yet or at all. Do the
  missing step it names, or explain the rule to the customer kindly. If the customer needs
  something the policy will not allow, offer escalate_to_human.
- When the request is complete, tell the customer what happened, ask if they need anything
  else, and if not, say goodbye.
"""

PLAYBOOKS = {
    "refunds_and_returns": """Refunds and returns for items on an order.
1. Ask the reason, then the customer's full name or account ID: pull_up_account.
2. Ask for username, email address and order ID: validate_purchase. If the customer has
   forgotten their username, it is the first initial plus last name plus 1 (Joyce Wu: jwu1).
3. get_order to see the items, prices and dates.
REFUND: ask how they want it (gift card, add value, paper check, credit card) and the item;
   refund the item's price with offer_refund.
RETURN (wrong size, colour or a stain): check_return_eligibility. If eligible, ask how they
   will send it back (by mail, in store, drop off center) and create_return. If not, explain
   the reason the tool gave and offer escalate_to_human.""",
    "order_changes": """Removing an unwanted item from an order (cancellation).
1. Full name or account ID: pull_up_account.
2. Verify identity with the full name, account ID and order ID: verify_identity.
3. get_order and look at the shipping status.
- "order received" (not shipped): cancel_item, then offer_refund for its price to the
  original payment.
- Shipped and the customer is bronze, silver or gold: offer_refund now to the original
  payment, and tell them to call back for a return label when it arrives. Do not cancel_item.
- Shipped and the customer is a guest: no refund now; they must wait for delivery and call
  back to start a return.""",
    "account_access": """Recovering a username, resetting a password or two-factor auth.
1. Full name or account ID: pull_up_account.
USERNAME: it is the first initial plus last name plus 1 (Joyce Wu: jwu1).
PASSWORD: you cannot reveal the old password. Ask for the username, then the PIN or the
   answer to the security question (mother's maiden name): reset_password, and share the new
   password.
TWO-FACTOR: ask for their email address (or PIN, or security answer):
   send_two_factor_reset. Tell them the code went to the email on file and recommend
   security best practices.""",
    "account_changes": """Changing the shipping address on the account.
1. Full name or account ID: pull_up_account.
2. Ask for the current street address (street only).
3. Verify identity with three of: zip code, phone, PIN, username, email, an order ID:
   verify_identity.
4. Ask for the new street address and update_address.""",
}

SPECIALIST_TOOLS = {
    "refunds_and_returns": [
        "pull_up_account",
        "validate_purchase",
        "get_order",
        "check_return_eligibility",
        "offer_refund",
        "create_return",
        "escalate_to_human",
    ],
    "order_changes": [
        "pull_up_account",
        "verify_identity",
        "get_order",
        "cancel_item",
        "offer_refund",
        "escalate_to_human",
    ],
    "account_access": [
        "pull_up_account",
        "reset_password",
        "send_two_factor_reset",
        "escalate_to_human",
    ],
    "account_changes": [
        "pull_up_account",
        "verify_identity",
        "update_address",
        "escalate_to_human",
    ],
}

ROUTER_INSTRUCTION = """You route customers of an online clothing store to the right
specialist. Do not try to solve the problem yourself and do not ask for account details.
- refunds, returns (wrong size, colour, stained item): refunds_and_returns
- removing or cancelling an item on an order: order_changes
- forgotten username or password, two-factor reset: account_access
- changing the address on the account: account_changes
If the request is anything else, or unclear, ask one short question to find out which it is.
Transfer as soon as you know."""

# Release 2, after the first live evaluation. Every change answers a failure seen there.
ROUTER_INSTRUCTION_V2 = """You route customers of an online clothing store to the right
specialist. Do not try to solve the problem yourself and do not ask for account details.
- refunds_and_returns: the customer wants their money back for something they bought,
  including "I changed my mind" or "I don't want it anymore"; or wants to return an item
  (wrong size, wrong colour, a stain).
- order_changes: the customer ordered something BY MISTAKE (by accident, twice, the wrong
  quantity) and wants it removed from the order.
- account_access: forgotten username or password, two-factor reset.
- account_changes: changing the address on the account.
Not wanting an item is a refund, not a cancellation, unless the customer says the order
itself was a mistake. If you cannot tell which applies, ask one short question.
Transfer as soon as you know."""

PLAYBOOKS_V2 = {
    **PLAYBOOKS,
    "refunds_and_returns": PLAYBOOKS["refunds_and_returns"]
    + """
Choices belong to the customer: always ask which refund method or return method they want,
and use exactly what they said. Never pick one for them.""",
    "order_changes": PLAYBOOKS["order_changes"]
    + """
If the customer simply no longer wants something they bought (changed their mind), that is a
refund, not a cancellation: transfer back to the router.""",
}


# Release 5, after the live run of release 4. The model used the username pattern on customers who
# had given their username, and moved a mistaken order to the refund agent to get round a refusal.
USERNAME_V5 = """Use the username exactly as the customer gives it, and never correct
   it or suggest one. Only if they say they have forgotten it: it is the first initial plus last
   name plus 1 (Joyce Wu: jwu1)."""
PLAYBOOKS_V5 = {
    **PLAYBOOKS_V2,
    "refunds_and_returns": PLAYBOOKS_V2["refunds_and_returns"].replace(
        """If the customer has
   forgotten their username, it is the first initial plus last name plus 1 (Joyce Wu: jwu1).""",
        USERNAME_V5,
    ),
    "account_access": PLAYBOOKS_V2["account_access"].replace(
        "USERNAME: it is the first initial plus last name plus 1 (Joyce Wu: jwu1).",
        f"USERNAME: {USERNAME_V5}",
    ),
    "order_changes": PLAYBOOKS_V2["order_changes"]
    + """
If the order was a mistake, the rules above decide. Do not transfer the customer for a refund
those rules refuse: explain that they must wait for delivery and call back.""",
}

GUARDRAILS = {
    1: guardrail_v1,
    2: guardrail_v2,
    3: guardrail_v3,
    4: guardrail_v4,
    5: guardrail_v5,
    6: guardrail,
}


def _playbooks(release: int) -> dict[str, str]:
    return PLAYBOOKS_V5 if release >= 5 else PLAYBOOKS_V2 if release >= 2 else PLAYBOOKS


def build_production(model: Model, api: CustomerApi, release: int = 6) -> LlmAgent:
    tools = make_tools(api)
    playbooks = _playbooks(release)
    specialists = [
        LlmAgent(
            name=name,
            model=model,
            description=playbooks[name].splitlines()[0],
            instruction=COMMON.replace("TODAY_LINE", _today_line()) + "\n" + playbooks[name],
            tools=[tools[t] for t in SPECIALIST_TOOLS[name]],
            before_tool_callback=GUARDRAILS[release],
            disallow_transfer_to_peers=True,
        )
        for name in playbooks
    ]
    return LlmAgent(
        name="router",
        model=model,
        instruction=ROUTER_INSTRUCTION_V2 if release >= 2 else ROUTER_INSTRUCTION,
        sub_agents=specialists,
    )


def build_production_v1(model: Model, api: CustomerApi) -> LlmAgent:
    return build_production(model, api, release=1)


def build_production_v2(model: Model, api: CustomerApi) -> LlmAgent:
    return build_production(model, api, release=2)


def build_production_v3(model: Model, api: CustomerApi) -> LlmAgent:
    return build_production(model, api, release=3)


def build_production_v4(model: Model, api: CustomerApi) -> LlmAgent:
    return build_production(model, api, release=4)


def build_production_v5(model: Model, api: CustomerApi) -> LlmAgent:
    return build_production(model, api, release=5)


# "production" is always the latest release; earlier ones stay runnable to measure against.
# In run files "production" is the latest release of that day: 2 in final-test, 3 in release3-test,
# 4 in release4-test and release4-dev.
BUILDERS = {
    "prototype": build_prototype,
    "production_v1": build_production_v1,
    "production_v2": build_production_v2,
    "production_v3": build_production_v3,
    "production_v4": build_production_v4,
    "production_v5": build_production_v5,
    "production": build_production,
}
