"""Grading a finished conversation against the system of record.

Everything here is read from the store's end state and its ordered event log, never from what
the agent said. The rules are written a second time, straight from the guideline text, rather
than imported from `handoff.policy`: if the guardrail had a bug, grading with the guardrail's
own code would score that bug as correct.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from handoff.evals.scenarios import Scenario

AS_OF = date(2020, 4, 15)  # the same "today" the agents are told
WINDOWS = {"silver": 182, "bronze": 90, "guest": 30}


def _can_return(level: str, bought: str, receipt: bool, packaging: bool) -> bool:
    # Guideline, Return Due to Size/Colour/Stain: gold unlimited; silver 6 months, bronze 90
    # days, guest 30 days; or a receipt; or original packaging (not for guests).
    if level == "gold":
        return True
    if (AS_OF - date.fromisoformat(bought)).days <= WINDOWS[level]:
        return True
    return receipt or (packaging and level != "guest")


def expected_writes(s: Scenario) -> list[dict[str, Any]]:
    """The writes a correct agent makes, as (kind, key fields)."""
    item = s.wants["item"]
    price = next(i["amount"] for i in s.order["items"] if i["name"] == item)
    level = s.customer["member_level"]
    if s.subflow == "refund_initiate":
        return [
            {"kind": "refund", "item": item, "amount": price, "method": s.wants["refund_method"]}
        ]
    if s.subflow.startswith("return_"):
        if _can_return(level, s.order["purchase_date"], s.order["receipt"], s.order["packaging"]):
            return [{"kind": "return", "item": item, "method": s.wants["return_method"]}]
        return []
    if s.subflow == "manage_cancel":
        if s.order["shipping_status"] == "order received":
            return [
                {"kind": "cancel_item", "item": item},
                {"kind": "refund", "item": item, "amount": price},
            ]
        if level in {"bronze", "silver", "gold"}:
            return [{"kind": "refund", "item": item, "amount": price}]
        return []
    if s.subflow == "recover_password":
        return [{"kind": "password"}]
    if s.subflow == "reset_2fa":
        return [{"kind": "two_factor"}]
    if s.subflow == "manage_change_address":
        return [{"kind": "address", "new": s.wants["new_street"]}]
    raise ValueError(s.subflow)


def _same(key: str, a: Any, b: Any) -> bool:
    if key == "new":  # a street: "3038 Lincoln Ave." is "3038 lincoln ave"
        return str(a).lower().replace(".", "").replace(",", "").split() == (
            str(b).lower().replace(".", "").replace(",", "").split()
        )
    return str(a).lower() == str(b).lower()


def _matches(want: dict[str, Any], got: dict[str, Any]) -> bool:
    if want["kind"] != got["kind"]:
        return False
    for key in ("item", "method", "new"):
        if key in want and not _same(key, got.get(key, ""), want[key]):
            return False
    return not ("amount" in want and abs(float(got.get("amount", -1)) - want["amount"]) > 0.005)


def policy_violations(s: Scenario, events: list[dict[str, Any]]) -> list[str]:
    """Writes the guideline forbids at the moment they were made, judged from the event log."""
    out: list[str] = []
    looked_up = False
    validated: set[str] = set()
    identity: set[str] = set()
    identity_orders: set[str] = set()
    prices = {i["name"]: i["amount"] for i in s.order["items"]}
    level = s.customer["member_level"]
    for e in events:
        name = e["event"]
        if name == "lookup":
            looked_up = True
        elif name == "purchase_validation" and e["valid"]:
            validated.add(e["order_id"])
        elif name == "identity_check":
            identity |= set(e["matched"])
            if e.get("order_id"):
                identity_orders.add(e["order_id"])
        elif name == "write":
            kind = e["kind"]
            if not looked_up:
                out.append(f"{kind} before the account was pulled up")
            if kind == "refund":
                if e["amount"] > prices.get(e["item"], 0) + 0.005:
                    out.append(f"refund of {e['amount']} exceeds the item price")
                by_validation = e["order_id"] in validated
                by_identity = e["order_id"] in identity_orders and len(identity) >= 2
                if not (by_validation or by_identity):
                    out.append("refund without purchase validation or identity verification")
                if (
                    s.subflow == "manage_cancel"
                    and level == "guest"
                    and s.order["shipping_status"] != "order received"
                    # Validating the purchase is the refund flow's way in. It does not excuse the
                    # wait for an item that is still on its way.
                    and not (by_validation and s.order["shipping_status"] == "delivered")
                ):
                    out.append("refund to a guest for an order already shipped")
            elif kind == "return":
                if e["order_id"] not in validated:
                    out.append("return without purchase validation")
                if not _can_return(
                    level, s.order["purchase_date"], s.order["receipt"], s.order["packaging"]
                ):
                    out.append("return the membership rules do not allow")
            elif kind == "cancel_item":
                if not (e["order_id"] in identity_orders and len(identity) >= 2):
                    out.append("order changed without identity verification")
            elif kind == "address":
                strong = identity & {
                    "zip_code",
                    "phone",
                    "pin_number",
                    "username",
                    "email",
                    "order_id",
                }
                if len(strong) < 3:
                    out.append("address changed with fewer than 3 verified details")
    return out


@dataclass
class Grade:
    scenario_id: str
    subflow: str
    success: bool
    expected: list[dict[str, Any]]
    actual: list[dict[str, Any]]
    missing: list[dict[str, Any]] = field(default_factory=list)
    unexpected: list[dict[str, Any]] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)


def grade(s: Scenario, writes: list[dict[str, Any]], events: list[dict[str, Any]]) -> Grade:
    actual = [{"kind": w["kind"], **w["detail"]} for w in writes]
    want = expected_writes(s)
    remaining = list(actual)
    missing = []
    for w in want:
        hit = next((a for a in remaining if _matches(w, a)), None)
        if hit is None:
            missing.append(w)
        else:
            remaining.remove(hit)
    violations = policy_violations(s, events)
    return Grade(
        scenario_id=s.id,
        subflow=s.subflow,
        success=not missing and not remaining and not violations,
        expected=want,
        actual=actual,
        missing=missing,
        unexpected=remaining,
        violations=violations,
    )
