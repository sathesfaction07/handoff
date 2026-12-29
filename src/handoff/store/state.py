"""In-memory records for accounts, orders and the writes made against them."""

from __future__ import annotations

import secrets
import threading
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Item:
    name: str
    amount: float


@dataclass
class Account:
    account_id: str
    customer_name: str
    username: str
    email: str
    phone: str
    member_level: str  # guest | bronze | silver | gold
    pin_number: str
    security_answer: str
    zip_code: str
    street_address: str
    full_address: str
    password_resets: int = 0
    two_factor_resets: int = 0
    address_history: list[str] = field(default_factory=list)


@dataclass
class Order:
    order_id: str
    account_id: str
    items: list[Item]
    purchase_date: str  # ISO date
    shipping_status: str  # order received | in transit | out for delivery | delivered
    packaging: bool  # still in original packaging
    receipt: bool
    removed_items: list[str] = field(default_factory=list)


@dataclass
class Write:
    """One state-changing call, as the system of record saw it."""

    kind: str  # refund | return | cancel_item | password | two_factor | address
    conversation_id: str
    idempotency_key: str
    detail: dict[str, Any]


class Store:
    """Thread-safe in-memory store. One instance per conversation in evals, so runs are
    isolated and the end state of each conversation can be read back exactly."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.accounts: dict[str, Account] = {}
        self.orders: dict[str, Order] = {}
        self.writes: list[Write] = []
        self.audit: list[dict[str, Any]] = []
        # Ordered record of what the system of record confirmed: lookups, identity checks,
        # purchase validations and writes. Evals judge policy compliance from this, not from
        # anything the agent says about itself.
        self.events: list[dict[str, Any]] = []
        self._by_key: dict[str, Write] = {}

    # -- seeding -------------------------------------------------------------------------
    def add_account(self, account: Account) -> None:
        self.accounts[account.account_id] = account

    def add_order(self, order: Order) -> None:
        self.orders[order.order_id] = order

    # -- lookups ---------------------------------------------------------------------------
    def find_account(self, customer_name: str = "", account_id: str = "") -> Account | None:
        if account_id and account_id.strip() in self.accounts:
            return self.accounts[account_id.strip()]
        named = self.named(customer_name)
        return named[0] if named else None

    def named(self, customer_name: str) -> list[Account]:
        wanted = " ".join(customer_name.lower().split())
        return [a for a in self.accounts.values() if wanted and a.customer_name.lower() == wanted]

    # -- writes ----------------------------------------------------------------------------
    def record(self, kind: str, conversation_id: str, key: str, detail: dict[str, Any]) -> Write:
        """Store a write once per idempotency key. A retried request with the same key gets
        the original write back instead of applying it twice."""
        with self._lock:
            if key in self._by_key:
                return self._by_key[key]
            write = Write(kind, conversation_id, key, detail)
            self._by_key[key] = write
            self.writes.append(write)
            self.events.append(
                {"event": "write", "kind": kind, "conversation_id": conversation_id, **detail}
            )
            return write

    def locked(self) -> threading.RLock:
        """Hold this to look at the records and write to them as one step."""
        return self._lock

    def done(self, key: str) -> Write | None:
        """The write already made for this key, if any. Look here first: a repeated request must
        get its first answer, even where that first try changed what would now be allowed."""
        return self._by_key.get(key)

    def event(self, name: str, conversation_id: str, **detail: Any) -> None:
        with self._lock:
            self.events.append({"event": name, "conversation_id": conversation_id, **detail})

    def refunded_total(self, order_id: str) -> float:
        return sum(
            w.detail["amount"]
            for w in self.writes
            if w.kind == "refund" and w.detail["order_id"] == order_id
        )

    def count(self, kind: str, account_id: str) -> int:
        return sum(
            1 for w in self.writes if w.kind == kind and w.detail["account_id"] == account_id
        )

    def log(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.audit.append(entry)

    def snapshot(self) -> dict[str, Any]:
        return {
            "accounts": {k: asdict(v) for k, v in self.accounts.items()},
            "orders": {k: asdict(v) for k, v in self.orders.items()},
            "writes": [asdict(w) for w in self.writes],
            "events": list(self.events),
        }


def new_password() -> str:
    return "tmp-" + secrets.token_urlsafe(6)
