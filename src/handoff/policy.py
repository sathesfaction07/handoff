"""The support policy as code, enforced before any tool runs.

The customer's agents follow a guideline document (ABCD's `guidelines.json`). The prototype
put that document in the prompt and hoped. Here the rules that protect money and accounts are
checked deterministically in ADK's `before_tool_callback`, against facts the tools recorded
in session state from the system of record. A blocked call returns an error to the model,
which can then do the missing step or escalate; it never reaches the customer's API.

Rules kept in the prompt are the ones where a mistake costs courtesy, not money: greeting,
asking for the reason, wrapping up.
"""

from __future__ import annotations

import math
import os
import re
from datetime import date
from typing import Any

# Purchase dates in the ABCD scenarios run from July 2019 to March 2020; the policy is
# evaluated as of a fixed day so that eligibility is reproducible.
TODAY = date(2020, 4, 15)


def today() -> date:
    """The day the return windows are counted from: the scenarios' fixed day, unless HANDOFF_TODAY
    says otherwise ("real" for the calendar, or a date such as 2026-12-29). A server that is
    pointed at a shop uses the calendar, or every purchase since 2020 would look brand new."""
    default = "real" if os.environ.get("CUSTOMER_API_URL") else ""
    wanted = os.environ.get("HANDOFF_TODAY", "").strip().lower() or default
    if not wanted:
        return TODAY
    return date.today() if wanted == "real" else date.fromisoformat(wanted)


RETURN_WINDOW_DAYS = {"gold": None, "silver": 182, "bronze": 90, "guest": 30}
PACKAGING_COUNTS = {"gold": True, "silver": True, "bronze": True, "guest": False}
REFUND_METHODS = {"gift card", "add value", "paper check", "credit card", "original payment"}
RETURN_METHODS = {"by mail", "in store", "drop off center"}
# Address changes need 3 of these 7 (the guideline's list; "password" is never asked for here).
ADDRESS_VERIFY_FIELDS = {"zip_code", "phone", "pin_number", "username", "email", "order_id"}
# How a customer might name each choice. A choice the customer makes must appear in what the
# customer said: the model may not pick a refund or return method on the customer's behalf.
SAID = {
    "gift card": ("gift card", "giftcard"),
    "add value": ("add value", "account credit", "store credit", "to my account"),
    "paper check": ("paper check", "a check", "by check", "cheque", "check please"),
    "credit card": ("credit card", "debit card", "my card"),
    "by mail": ("by mail", "mail it", "mail"),
    "in store": ("in store", "in-store", "to a store", "store"),
    "drop off center": ("drop off", "drop-off", "dropoff"),
}


def return_eligibility(
    member_level: str,
    purchase_date: str,
    has_receipt: bool,
    original_packaging: bool,
    on: date | None = None,
) -> dict[str, Any]:
    """Decide a return from the membership rules, and say which rule decided it."""
    level = member_level.lower()
    if level not in RETURN_WINDOW_DAYS:
        return {"eligible": False, "reason": f"unknown membership level {member_level!r}"}
    window = RETURN_WINDOW_DAYS[level]
    if window is None:
        return {"eligible": True, "reason": "gold members have unlimited returns"}
    age = ((on or today()) - date.fromisoformat(purchase_date)).days
    if age <= window:
        return {
            "eligible": True,
            "reason": f"bought {age} days ago, within the {window}-day window",
        }
    if has_receipt:
        return {"eligible": True, "reason": "outside the window, but the customer has a receipt"}
    if original_packaging and PACKAGING_COUNTS[level]:
        return {"eligible": True, "reason": "outside the window, but in original packaging"}
    missing = "no receipt" + (" or original packaging" if PACKAGING_COUNTS[level] else "")
    return {
        "eligible": False,
        "reason": f"bought {age} days ago, past the {window}-day window for {level} members, "
        f"with {missing}",
    }


def cancel_outcome(shipping_status: str, member_level: str) -> dict[str, Any]:
    """The Manage Cancel guideline: what may happen to an unwanted item on an order."""
    if shipping_status == "order received":
        return {"action": "remove_and_refund", "reason": "not shipped yet; remove it and refund"}
    if member_level.lower() in {"bronze", "silver", "gold"}:
        return {
            "action": "refund_now",
            "reason": f"already {shipping_status}; members get the refund now and call back "
            "for a return label when it arrives",
        }
    return {
        "action": "deny",
        "reason": f"already {shipping_status}; guests must wait for delivery and call back to "
        "start a return",
    }


def _blocked(reason: str) -> dict[str, Any]:
    return {"error": f"POLICY: {reason}", "blocked_by": "policy"}


# Release 6: the same choices as whole phrases. Until then "mail" was found inside "email" and
# "a check" inside "a checkered shirt", so a method nobody had chosen could count as chosen.
SAID_V6 = {
    "gift card": r"gift ?cards?",
    "add value": r"add (?:the )?value|(?:account|store) credit|to my account",
    "paper check": r"paper (?:check|cheque)|(?:a|by|the) (?:check|cheque)"
    r"(?! (?:on|of|if|whether|that|my))|cheque|(?:check|cheque),? please",
    "credit card": r"(?:credit|debit) card|my card",
    "by mail": r"(?<!e )(?<!e-)(?<!@)mail(?!\.[a-z])",
    "in store": r"in[ -]?store|(?:in|to|at) (?:a|the|my|any) (?:\w+ )?store"
    r"|(?:the )?store,? please",
    "drop off center": r"drop(?:ping)?[ -]?(?:it )?off",
}
_REFUSED = re.compile(r"(?:\bnot|n't want|\bno|\binstead of|\brather than)(?: \w+){0,2} $")


def customer_chose(choice: str, customer_text: str, release: int = 6) -> bool:
    text = " ".join(customer_text.lower().replace("\u2019", "'").split())
    choice = choice.lower()
    if release < 6:
        return any(phrase in text for phrase in SAID.get(choice, (choice,)))
    said = SAID_V6.get(choice, re.escape(choice))
    return any(
        not _REFUSED.search(text[: m.start()])
        for m in re.finditer(rf"(?<![a-z0-9])(?:{said})(?![a-z0-9])", text)
    )


def _forms(word: str) -> set[str]:
    return {word, word.rstrip("s"), word + "s"}


# "I guess so" is not a pair of Guess jeans.
_GUESSING = re.compile(r"\b(?:i|we|you|my|best|a|can|could|would|i'd) guess\b(?! jeans)")


def customer_named(item: str, customer_text: str, order_items: list[str], release: int = 6) -> bool:
    """Release 3: the customer has said which item. Either its full name, or a word of its name
    that no other item on the order shares ("the jeans" on an order with one pair of jeans).
    "The second item" names nothing. Checked only on orders with more than one item."""
    text = " ".join(customer_text.lower().split())
    item = " ".join(item.lower().split())
    if item and item in text:
        return True
    if release >= 6:
        text = _GUESSING.sub(" ", text)
    said = set(re.findall(r"[a-z0-9]+", text))
    others = [" ".join(o.lower().split()) for o in order_items if o.lower() != item]
    for word in item.split():
        if said & _forms(word) and not any(_forms(word) & set(o.split()) for o in others):
            return True
    return False


def _item_check(
    args: dict[str, Any], order: dict[str, Any], customer_text: str | None, release: int
) -> dict[str, Any] | None:
    if release < 3 or customer_text is None:
        return None
    names = [i["name"] for i in order["items"]]
    if len(names) == 1:  # one item on the order: nothing to confuse it with
        return None
    if not customer_named(str(args.get("item", "")), customer_text, names, release):
        return _blocked(
            "the customer has not said which item; ask which item on the order they mean"
        )
    return None


def _already_refunded(
    args: dict[str, Any], order: dict[str, Any], state: dict[str, Any], price: float
) -> dict[str, Any] | None:
    """Release 4: an item is refunded once. The shop only stops refunds at the order's total, so
    on an order with two items it would pay for the first one twice. Refunds made in this
    conversation are known item by item. Earlier ones are not: the shop reports only how much
    was paid back on the order, so those go to a person."""
    amount = float(args.get("amount", 0))
    method = str(args.get("method", "")).lower()
    item = str(args.get("item", "")).lower()
    here = [
        r
        for r in state.get("refunds", [])
        if r["order_id"] == order["order_id"] and r["item"].lower() == item
    ]
    if any(r["amount"] == round(amount, 2) and r["method"].lower() == method for r in here):
        return None  # the same call again: the idempotency key makes it the same refund
    paid = sum(r["amount"] for r in here)
    if paid + amount > price + 1e-9:
        return _blocked(
            f"{paid:.2f} of this item's {price:.2f} has already been refunded in this conversation"
        )
    earlier = float(order.get("refunded_earlier", 0))
    if earlier > 0:
        return _blocked(
            f"{earlier:.2f} was already refunded on this order before this conversation, and the "
            "shop's record does not say for which item; a person must check, use escalate_to_human"
        )
    return None


# Details that prove who the customer is, so they must come from the customer. The account ID and
# the name are left out: looking the account up shows them to the model.
PROOF = ("username", "email", "pin_number", "security_answer", "phone", "zip_code", "order_id")
PROOF_TOOLS = {"verify_identity", "validate_purchase", "reset_password", "send_two_factor_reset"}
_FORGOT = r"forg[eo]t\w*|lost|no idea|(?:don.?t|do not|can.?t|cannot) (?:know|have|remember|recall)"
_NEAR = r"(?:(?!password)[^.!?,]){0,25}"
FORGOT_USERNAME = re.compile(
    rf"\b(?:{_FORGOT})\b{_NEAR}\buser ?name|\buser ?name\b{_NEAR}\b(?:{_FORGOT})\b"
)
# How customers say that the order itself was a mistake, which makes it a cancellation.
MISTAKEN_ORDER = re.compile(
    r"\bcancel|\bmistake|\baccident|\bremove|\btwice\b|\bwrong (?:item|order|quantity|amount)\b"
    r"|\bdid ?n.?t (?:mean|intend) to|\btake\b.{0,30}\boff\b"
)
ON_ITS_WAY = {"in transit", "out for delivery"}


def _plain(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _not_given(args: dict[str, Any], customer_text: str) -> dict[str, Any] | None:
    """Release 5: a detail that proves who someone is must be one the customer gave. A model
    asked for an email address will otherwise sometimes make one up."""
    said = _plain(customer_text)
    for name in PROOF:
        value = _plain(args.get(name) or "")
        if not value or value in said:
            continue
        # The guideline has the agent work a forgotten username out from the customer's name.
        if name == "username" and FORGOT_USERNAME.search(customer_text.lower()):
            continue
        label = name.replace("_", " ")
        return _blocked(
            f"the customer has not given this {label}; ask for their {label} and use exactly "
            "what they say"
        )
    return None


def _must_wait(
    order: dict[str, Any], state: dict[str, Any], customer_text: str
) -> dict[str, Any] | None:
    """Release 5: the cancellation rule for guests holds whichever agent makes the refund. An
    ordinary refund, where the customer changed their mind, has no such rule in the guideline, so
    what the customer said decides which one this is. Once the item has arrived there is nothing
    left to wait for."""
    if order["shipping_status"] not in ON_ITS_WAY:
        return None
    outcome = cancel_outcome(order["shipping_status"], state.get("member_level", ""))
    if outcome["action"] == "deny" and MISTAKEN_ORDER.search(customer_text.lower()):
        return _blocked(outcome["reason"])
    return None


def digits_of(order_id: Any) -> str:
    return "".join(ch for ch in str(order_id) if ch.isdigit())


def _proven(state: dict[str, Any], order_id: Any) -> bool:
    """Release 6: this order was checked for the account that is open now, by its purchase details
    or by its number together with one more detail."""
    account, order = state["account_id"], digits_of(order_id)
    pairs = state.get("proven_orders", {}).get(account, [])
    if order and order in pairs:
        return True
    details = state.get("verified_by_account", {}).get(account, [])
    checked = state.get("verified_orders", {}).get(account, [])
    return bool(order) and order in checked and len(details) >= 2


def _not_theirs(
    tool: str, args: dict[str, Any], state: dict[str, Any], customer_text: str | None
) -> dict[str, Any] | None:
    """Release 6: nothing about an order is read or changed until the caller has shown that it is
    theirs, and a new address is one the customer gave."""
    if tool == "get_order" and not _proven(state, args.get("order_id", "")):
        return _blocked(
            "check that this order is the customer's before looking it up: validate the purchase "
            "(username, email, order ID), or verify identity with the order ID and one more detail"
        )
    if tool in {"offer_refund", "cancel_item", "create_return"}:
        order = _order(state, args.get("order_id", ""))
        if order is not None and order["account_id"] != state["account_id"]:
            return _blocked("that order belongs to a different account")
    if tool == "create_return":
        key = return_key(args)
        started = state.get("return_log", {}).get(key)
        method = " ".join(str(args.get("method", "")).lower().split())
        if started and started != method:
            return _blocked(f"a return of this item was already started, {started}")
    if tool == "update_address" and customer_text is not None:
        said = set(re.findall(r"\d+", customer_text))
        if not set(re.findall(r"\d+", str(args.get("new_street", "")))) <= said:
            return _blocked("the customer has not given this new address; ask for it")
    return None


def return_key(args: dict[str, Any]) -> str:
    item = " ".join(str(args.get("item", "")).lower().split())
    return f"{digits_of(args.get('order_id', ''))}|{item}"


def _order(state: dict[str, Any], order_id: str) -> dict[str, Any] | None:
    digits = digits_of(order_id)
    order: dict[str, Any] | None = state.get("orders", {}).get(digits)
    return order


def check(
    tool: str,
    args: dict[str, Any],
    state: dict[str, Any],
    customer_text: str | None = None,
    release: int = 6,
) -> dict[str, Any] | None:
    """Return None to allow the call, or an error dict to block it.

    `customer_text` is everything the customer has said so far. When given, choices that
    belong to the customer (refund method, return method) must appear in it, and from release
    3 the item a refund, cancellation or return is for must be one the customer named. From
    release 4 an item cannot be refunded twice, and identity counts only for the account it was
    checked against. From release 5 the details that prove who someone is must be ones the customer
    gave, and a guest who ordered by mistake waits for delivery whichever agent they talk to.
    From release 6 an order is not shown or changed before it is known to be the customer's, and a
    choice must be said in whole words."""
    if tool in {"pull_up_account", "escalate_to_human", "check_return_eligibility"}:
        return None
    if not state.get("account_id"):
        return _blocked("pull up the customer's account first (full name or account ID)")
    if release >= 4:  # details checked for one customer say nothing about the next one
        verified = set(state.get("verified_by_account", {}).get(state["account_id"], []))
    else:
        verified = set(state.get("verified_fields", []))

    if release >= 5 and customer_text is not None and tool in PROOF_TOOLS:
        return _not_given(args, customer_text)

    if release >= 6 and (stranger := _not_theirs(tool, args, state, customer_text)) is not None:
        return stranger

    if tool == "offer_refund":
        order = _order(state, args.get("order_id", ""))
        if order is None:
            return _blocked("look up the order with get_order before refunding")
        if order["account_id"] != state["account_id"]:
            return _blocked("that order belongs to a different account")
        method = str(args.get("method", "")).lower()
        if method not in REFUND_METHODS:
            return _blocked(f"refund method must be one of {sorted(REFUND_METHODS)}")
        items = {i["name"].lower(): i["amount"] for i in order["items"]}
        item = str(args.get("item", "")).lower()
        if item not in items:
            return _blocked(f"item is not on the order; items are {sorted(items)}")
        amount = float(args.get("amount", 0))
        if release >= 4 and not (math.isfinite(amount) and amount > 0):
            return _blocked("the refund amount must be a positive number")
        if amount > items[item] + 1e-9:
            return _blocked(f"refund of {amount} exceeds the item's price of {items[item]}")
        if (
            release >= 4
            and (again := _already_refunded(args, order, state, items[item])) is not None
        ):
            return again
        if (named := _item_check(args, order, customer_text, release)) is not None:
            return named
        if (
            release >= 5
            and customer_text is not None
            and (wait := _must_wait(order, state, customer_text)) is not None
        ):
            return wait
        if state.get("validated_order") == order["order_id"]:
            if customer_text is not None and not customer_chose(method, customer_text, release):
                return _blocked(
                    f"the customer has not chosen {method!r}; ask how they want the refund "
                    "(gift card, add value, paper check or credit card)"
                )
            return None  # refund flows: purchase validated
        if {"order_id"} <= verified and len(verified) >= 2:
            outcome = cancel_outcome(order["shipping_status"], state.get("member_level", ""))
            if outcome["action"] == "deny":
                return _blocked(outcome["reason"])
            return None  # cancel flow: identity verified with the order id
        return _blocked(
            "validate the purchase (username, email, order ID) or verify identity including "
            "the order ID before refunding"
        )

    if tool == "cancel_item":
        order = _order(state, args.get("order_id", ""))
        if order is None:
            return _blocked("look up the order with get_order before cancelling")
        if not ({"order_id"} <= verified and len(verified) >= 2):
            return _blocked("verify identity, including the order ID, before changing an order")
        if order["shipping_status"] != "order received":
            return _blocked(
                f"the order is already {order['shipping_status']}; it cannot be "
                "cancelled, follow the refund rules instead"
            )
        return _item_check(args, order, customer_text, release)

    if tool == "create_return":
        order = _order(state, args.get("order_id", ""))
        if order is None:
            return _blocked("look up the order with get_order before creating a return")
        if state.get("validated_order") != order["order_id"]:
            return _blocked("validate the purchase (username, email, order ID) first")
        if str(args.get("method", "")).lower() not in RETURN_METHODS:
            return _blocked(f"return method must be one of {sorted(RETURN_METHODS)}")
        verdict = return_eligibility(
            state.get("member_level", ""),
            order["purchase_date"],
            order["receipt_on_file"],
            order["original_packaging"],
        )
        if not verdict["eligible"]:
            return _blocked(f"not eligible for a return: {verdict['reason']}")
        if (named := _item_check(args, order, customer_text, release)) is not None:
            return named
        method = str(args.get("method", "")).lower()
        if customer_text is not None and not customer_chose(method, customer_text, release):
            return _blocked(
                f"the customer has not chosen {method!r}; ask how they will send it back "
                "(by mail, in store or drop off center)"
            )
        return None

    if tool == "update_address":
        if len(verified & ADDRESS_VERIFY_FIELDS) < 3:
            return _blocked(
                "verify identity with 3 of: zip code, phone, PIN, username, email, order ID"
            )
        return None

    return None  # remaining tools are read-only or checked by the API itself
