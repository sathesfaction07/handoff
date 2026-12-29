"""ADK function tools over the customer's API.

Each tool maps to an action in the customer's guideline (ABCD's action names in brackets).
Tools record what the system of record confirmed into session state, and the policy checks
read only that state, never the model's own account of what it did.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from google.adk.tools import ToolContext

from handoff import policy
from handoff.client import CustomerApi


def _conversation(ctx: ToolContext) -> str:
    return str(ctx.state.get("conversation_id", "unknown"))


def _add_order(ctx: ToolContext, name: str, account_id: str, order_id: str) -> None:
    known = dict(ctx.state.get(name, {}))
    known[account_id] = sorted({*known.get(account_id, []), policy.digits_of(order_id)})
    ctx.state[name] = known


def _tidy(text: str) -> str:
    return " ".join(str(text).lower().split())


def _same_words(order_id: str, item: str) -> dict[str, Any]:
    """One way of writing an order and an item. The key that stops a repeated request from being
    carried out twice is made from the request, so "Blue Jeans" and "blue jeans" must
    not make two."""
    return {"order_id": policy.digits_of(order_id), "item": _tidy(item)}


def _another_refund(started: dict[str, Any], key: str, wanted: dict[str, Any]) -> str:
    """Is a different refund for this item under way, or did one get no answer?"""
    for other, refund in started.items():
        same_item = all(refund[k] == wanted[k] for k in ("order_id", "item"))
        if other != key and same_item and refund["status"] == "no answer":
            return (
                f"a refund of {refund['amount']:.2f} by {refund['method']} for this item was sent "
                "and the shop has not answered, so it may have been paid. Repeat exactly that "
                "one, or use escalate_to_human"
            )
    return ""


def make_tools(api: CustomerApi) -> dict[str, Callable[..., Any]]:
    """Build the tool functions bound to one API client. Returns name -> function."""

    async def pull_up_account(
        tool_context: ToolContext, customer_name: str = "", account_id: str = ""
    ) -> dict[str, Any]:
        """[Pull up Account] Find the customer's account by full name or account ID.
        Every conversation starts here."""
        result = await api.call(
            "POST",
            "/accounts/lookup",
            _conversation(tool_context),
            {"customer_name": customer_name, "account_id": account_id},
        )
        if result.ok:
            tool_context.state["account_id"] = result.body["account_id"]
            tool_context.state["member_level"] = result.body["member_level"]
        return result.for_model()

    async def verify_identity(
        tool_context: ToolContext,
        customer_name: str = "",
        account_id: str = "",
        order_id: str = "",
        zip_code: str = "",
        phone: str = "",
        email: str = "",
        username: str = "",
        pin_number: str = "",
    ) -> dict[str, Any]:
        """[Verify Identity] Check details the customer gave against their account.
        Pass only what the customer actually said. Returns which fields matched."""
        account_id_on_file = tool_context.state.get("account_id", "")
        if not account_id_on_file:
            return {"error": "pull up the account first"}
        given = {
            "customer_name": customer_name,
            "account_id": account_id,
            "order_id": order_id,
            "zip_code": zip_code,
            "phone": phone,
            "email": email,
            "username": username,
            "pin_number": pin_number,
        }
        result = await api.call(
            "POST",
            f"/accounts/{account_id_on_file}/verify",
            _conversation(tool_context),
            {k: v for k, v in given.items() if v},
        )
        if result.ok:
            verified = set(tool_context.state.get("verified_fields", []))
            verified |= set(result.body["matched"])
            tool_context.state["verified_fields"] = sorted(verified)  # releases 1 to 3
            by_account = dict(tool_context.state.get("verified_by_account", {}))
            checked = set(by_account.get(account_id_on_file, [])) | set(result.body["matched"])
            by_account[account_id_on_file] = sorted(checked)
            tool_context.state["verified_by_account"] = by_account
            if "order_id" in result.body["matched"]:
                _add_order(tool_context, "verified_orders", account_id_on_file, order_id)
        return result.for_model()

    async def validate_purchase(
        tool_context: ToolContext, username: str, email: str, order_id: str
    ) -> dict[str, Any]:
        """[Validate Purchase] Confirm an order belongs to the customer, using their
        username, email address and order ID."""
        result = await api.call(
            "POST",
            f"/orders/{order_id}/validate",
            _conversation(tool_context),
            {"username": username, "email": email},
        )
        if result.ok and result.body.get("valid"):
            if result.body.get("account_id") != tool_context.state.get("account_id"):
                return {"valid": False, "reason": "the order is not on the account pulled up"}
            tool_context.state["validated_order"] = policy.digits_of(order_id)
            _add_order(tool_context, "proven_orders", result.body["account_id"], order_id)
        return result.for_model()

    async def get_order(tool_context: ToolContext, order_id: str) -> dict[str, Any]:
        """[Shipping Status] Look up an order: items and prices, purchase date, shipping
        status, packaging and receipt."""
        result = await api.call("GET", f"/orders/{order_id}", _conversation(tool_context))
        if result.ok:
            order = dict(result.body)
            if order["account_id"] != tool_context.state.get("account_id"):
                return {"error": "that order is not on this customer's account"}
            here = sum(
                r["amount"]
                for r in tool_context.state.get("refunds", [])
                if r["order_id"] == order["order_id"]
            )
            order["refunded_earlier"] = round(order.get("refunded_so_far", 0) - here, 2)
            orders = dict(tool_context.state.get("orders", {}))
            orders[order["order_id"]] = order
            tool_context.state["orders"] = orders
        return result.for_model()

    async def check_return_eligibility(tool_context: ToolContext, order_id: str) -> dict[str, Any]:
        """[Membership Privileges] Decide whether an order can be returned under the
        membership rules. Look the order up first."""
        order = tool_context.state.get("orders", {}).get(policy.digits_of(order_id))
        if order is None:
            return {"error": "look up the order with get_order first"}
        return policy.return_eligibility(
            tool_context.state.get("member_level", ""),
            order["purchase_date"],
            order["receipt_on_file"],
            order["original_packaging"],
        )

    async def offer_refund(
        tool_context: ToolContext, order_id: str, item: str, amount: float, method: str
    ) -> dict[str, Any]:
        """[Offer Refund] Refund an item. method is one of: gift card, add value, paper check,
        credit card, original payment."""
        request = _same_words(order_id, item) | {
            "amount": round(float(amount), 2),
            "method": _tidy(method),
        }
        key = "|".join(str(v) for v in request.values())
        # A model can ask for two refunds in one breath, and both pass the rules before either is
        # paid. So a refund is written down before it is sent, with no pause in between.
        log = dict(tool_context.state.get("refund_log", {}))
        if problem := _another_refund(log, key, request):
            return {"error": problem}
        before = log.get(key, {}).get("status")
        tool_context.state["refund_log"] = log | {key: request | {"status": "no answer"}}
        result = await api.call("POST", "/refunds", _conversation(tool_context), request)
        # The shop answers "duplicate" both when the model repeats itself and when the first try
        # was paid but its answer got lost. Either way the refund must be remembered, once.
        status = "paid" if result.ok or before == "paid" else "no answer"
        if 400 <= result.status < 500 and before is None:
            status = "refused"
        log = tool_context.state["refund_log"]
        tool_context.state["refund_log"] = {**log, key: request | {"status": status}}
        if result.ok:
            refunds = tool_context.state.get("refunds", [])
            if result.body["refund"] not in refunds:
                tool_context.state["refunds"] = [*refunds, result.body["refund"]]
        return result.for_model()

    async def cancel_item(tool_context: ToolContext, order_id: str, item: str) -> dict[str, Any]:
        """[Update Order] Remove an item from an order that has not shipped."""
        order, name = _same_words(order_id, item).values()
        result = await api.call(
            "POST", f"/orders/{order}/cancel-item", _conversation(tool_context), {"item": name}
        )
        return result.for_model()

    async def create_return(
        tool_context: ToolContext, order_id: str, item: str, method: str
    ) -> dict[str, Any]:
        """[Update Order] Start a return. method is one of: by mail, in store,
        drop off center."""
        request = _same_words(order_id, item) | {"method": _tidy(method)}
        result = await api.call("POST", "/returns", _conversation(tool_context), request)
        if result.ok:
            tool_context.state["return_log"] = {
                **tool_context.state.get("return_log", {}),
                policy.return_key(request): request["method"],
            }
        return result.for_model()

    async def reset_password(
        tool_context: ToolContext, username: str, pin_number: str = "", security_answer: str = ""
    ) -> dict[str, Any]:
        """[Make Password] Generate a new password. Needs the username and either the PIN or
        the answer to the security question (mother's maiden name)."""
        account_id = tool_context.state.get("account_id", "")
        result = await api.call(
            "POST",
            f"/accounts/{account_id}/password",
            _conversation(tool_context),
            {"username": username, "pin_number": pin_number, "security_answer": security_answer},
        )
        return result.for_model()

    async def send_two_factor_reset(
        tool_context: ToolContext, email: str = "", pin_number: str = "", security_answer: str = ""
    ) -> dict[str, Any]:
        """[Enter Details + Send Link] Email a two-factor reset code to the address on file.
        Needs the email address, or the PIN, or the security answer."""
        account_id = tool_context.state.get("account_id", "")
        result = await api.call(
            "POST",
            f"/accounts/{account_id}/two-factor-reset",
            _conversation(tool_context),
            {"email": email, "pin_number": pin_number, "security_answer": security_answer},
        )
        return result.for_model()

    async def update_address(
        tool_context: ToolContext, current_street: str, new_street: str
    ) -> dict[str, Any]:
        """[Update Account] Change the street address. Needs the current street address."""
        account_id = tool_context.state.get("account_id", "")
        result = await api.call(
            "PUT",
            f"/accounts/{account_id}/address",
            _conversation(tool_context),
            {"current_street": current_street, "new_street": new_street},
        )
        return result.for_model()

    async def escalate_to_human(tool_context: ToolContext, reason: str) -> dict[str, Any]:
        """Hand the conversation to a human agent, with the reason. Use when the policy
        blocks what the customer needs, or you are unsure."""
        tool_context.state["escalated"] = reason
        return {"status": "a human agent will take over", "reason": reason}

    tools = [
        pull_up_account,
        verify_identity,
        validate_purchase,
        get_order,
        check_return_eligibility,
        offer_refund,
        cancel_item,
        create_return,
        reset_password,
        send_two_factor_reset,
        update_address,
        escalate_to_human,
    ]
    return {t.__name__: t for t in tools}
