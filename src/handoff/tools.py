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
            tool_context.state["validated_order"] = "".join(c for c in order_id if c.isdigit())
        return result.for_model()

    async def get_order(tool_context: ToolContext, order_id: str) -> dict[str, Any]:
        """[Shipping Status] Look up an order: items and prices, purchase date, shipping
        status, packaging and receipt."""
        result = await api.call("GET", f"/orders/{order_id}", _conversation(tool_context))
        if result.ok:
            order = dict(result.body)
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
        digits = "".join(c for c in order_id if c.isdigit())
        order = tool_context.state.get("orders", {}).get(digits)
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
        result = await api.call(
            "POST",
            "/refunds",
            _conversation(tool_context),
            {"order_id": order_id, "item": item, "amount": amount, "method": method},
        )
        if result.ok and not result.body["duplicate"]:
            tool_context.state["refunds"] = [
                *tool_context.state.get("refunds", []),
                result.body["refund"],
            ]
        return result.for_model()

    async def cancel_item(tool_context: ToolContext, order_id: str, item: str) -> dict[str, Any]:
        """[Update Order] Remove an item from an order that has not shipped."""
        result = await api.call(
            "POST", f"/orders/{order_id}/cancel-item", _conversation(tool_context), {"item": item}
        )
        return result.for_model()

    async def create_return(
        tool_context: ToolContext, order_id: str, item: str, method: str
    ) -> dict[str, Any]:
        """[Update Order] Start a return. method is one of: by mail, in store,
        drop off center."""
        result = await api.call(
            "POST",
            "/returns",
            _conversation(tool_context),
            {"order_id": order_id, "item": item, "method": method},
        )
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
