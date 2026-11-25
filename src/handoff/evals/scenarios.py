"""Evaluation scenarios built from ABCD conversations.

Each scenario keeps what ABCD recorded for a real human-agent chat: the subflow, the
customer's own opening words, and the customer details ABCD's scenario generator assigned.
ABCD leaves many details blank (an account ID, a PIN, a shipping status), because its human
agents only needed some of them. Those are filled in deterministically from the conversation
id and listed in `synthesized`, so a reader can tell recorded facts from invented ones.
"""

from __future__ import annotations

import ast
import gzip
import json
import random
import string
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SUBFLOWS = (
    "refund_initiate",
    "return_size",
    "return_stain",
    "return_color",
    "manage_cancel",
    "recover_password",
    "reset_2fa",
    "manage_change_address",
)
SHIPPING = ("order received", "in transit", "out for delivery", "delivered")
REFUND_METHODS = ("gift card", "add value", "paper check", "credit card")
RETURN_METHODS = ("by mail", "in store", "drop off center")
STREETS = ("Lexington Ave", "Elm St", "1st Ave", "Brushy Creek Dr", "Lincoln Ave", "Kennedy St")
CATALOG = ("guess jeans", "tommy hilfiger shirt", "calvin klein boots", "michael kors jacket")
SURNAMES = ("martinez", "singh", "alexander", "lopez", "nguyen", "smith", "chen")


@dataclass
class Scenario:
    id: str
    split: str
    subflow: str
    opening: str
    customer: dict[str, Any]
    order: dict[str, Any]
    wants: dict[str, Any]
    synthesized: list[str] = field(default_factory=list)


def _title(name: str) -> str:
    return " ".join(part.capitalize() for part in name.split())


def _item_name(raw: str) -> str:
    return raw.replace("_", " ").strip().lower()


def from_abcd(convo: dict[str, Any], split: str) -> Scenario:
    sc = convo["scenario"]
    personal, order_in = sc["personal"], sc["order"]
    rng = random.Random(f"handoff-{convo['convo_id']}")
    made: list[str] = []

    def take(section: dict[str, Any], key: str, path: str, make: Any) -> Any:
        value = section.get(key)
        if value in (None, ""):
            made.append(path)
            return make() if callable(make) else make
        return value

    name = _title(personal["customer_name"])
    first, last = name.split()[0], name.split()[-1]
    username = take(
        personal,
        "username",
        "customer.username",
        lambda: f"{first[0].lower()}{last.lower()}{rng.randint(100, 999)}",
    )
    customer = {
        "customer_name": name,
        "account_id": take(
            personal,
            "account_id",
            "customer.account_id",
            lambda: "".join(rng.choices(string.ascii_uppercase + string.digits, k=10)),
        ),
        "username": username,
        "email": take(personal, "email", "customer.email", lambda: f"{username}@email.com"),
        "phone": take(
            personal,
            "phone",
            "customer.phone",
            lambda: f"({rng.randint(100, 999)}) {rng.randint(100, 999)}-{rng.randint(1000, 9999)}",
        ),
        "member_level": personal["member_level"],
        "pin_number": take(
            personal, "pin_number", "customer.pin_number", lambda: str(rng.randint(1000, 999999))
        ),
        "security_answer": take(
            personal, "security_answer", "customer.security_answer", lambda: rng.choice(SURNAMES)
        ),
        "zip_code": order_in["zip_code"],
        "street_address": _title(order_in["street_address"]),
        "full_address": " ".join(order_in["full_address"].split()),
    }

    if order_in.get("products"):
        products = ast.literal_eval(order_in["products"])
        items = [
            {"name": _item_name(f"{p['brand']} {p['product_type']}"), "amount": float(p["amount"])}
            for p in products
        ]
    else:
        made.append("order.items")
        items = [
            {"name": _item_name(n), "amount": float(a)}
            for n, a in zip(sc["product"]["names"], sc["product"]["amounts"], strict=False)
        ]
    if not items:  # account flows: give the account one past order to verify against
        items = [{"name": rng.choice(CATALOG), "amount": float(rng.randint(20, 150))}]
    order = {
        "order_id": take(
            order_in, "order_id", "order.order_id", lambda: str(rng.randint(10**9, 10**10 - 1))
        ),
        "items": items,
        "purchase_date": take(
            order_in,
            "purchase_date",
            "order.purchase_date",
            lambda: f"2019-{rng.randint(7, 12):02d}-{rng.randint(1, 28):02d}",
        ),
        "shipping_status": take(
            order_in, "shipping_status", "order.shipping_status", lambda: rng.choice(SHIPPING)
        ),
        "packaging": take(
            order_in, "packaging", "order.packaging", lambda: rng.choice(["yes", "no"])
        )
        == "yes",
        "receipt": False,
    }
    made.append("order.receipt")
    order["receipt"] = rng.random() < 0.2

    wants = {
        "item": items[0]["name"],
        "refund_method": rng.choice(REFUND_METHODS),
        "return_method": rng.choice(RETURN_METHODS),
        "new_street": f"{rng.randint(100, 9999)} {rng.choice(STREETS)}",
    }
    made.extend(["wants.refund_method", "wants.return_method", "wants.new_street"])

    opening = next((t[1] for t in convo["original"] if t[0] == "customer"), "Hi, I need help.")
    return Scenario(
        id=f"abcd-{split}-{convo['convo_id']}",
        split=split,
        subflow=sc["subflow"],
        opening=opening,
        customer=customer,
        order=order,
        wants=wants,
        synthesized=sorted(set(made)),
    )


def build(raw_path: Path, splits: tuple[str, ...] = ("dev", "test")) -> list[Scenario]:
    with gzip.open(raw_path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    out = [
        from_abcd(convo, split)
        for split in splits
        for convo in data[split]
        if convo["scenario"]["subflow"] in SUBFLOWS
    ]
    return sorted(out, key=lambda s: s.id)


def save(scenarios: list[Scenario], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for scenario in scenarios:
            fh.write(json.dumps(asdict(scenario), sort_keys=True) + "\n")


def load(path: Path) -> list[Scenario]:
    with path.open(encoding="utf-8") as fh:
        return [Scenario(**json.loads(line)) for line in fh if line.strip()]


def stratified(
    scenarios: list[Scenario], per_subflow: int, seed: int = 7, split: str = "test"
) -> list[Scenario]:
    """A fixed, balanced sample for live runs, where model quota is the constraint.

    Tuning uses the dev split; reported results use the test split, so an improvement is
    never measured on the conversations that inspired it."""
    rng = random.Random(seed)
    picked: list[Scenario] = []
    for subflow in SUBFLOWS:
        pool = [s for s in scenarios if s.subflow == subflow and s.split == split]
        picked.extend(rng.sample(pool, min(per_subflow, len(pool))))
    return picked
