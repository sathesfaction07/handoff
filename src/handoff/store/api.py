"""HTTP API over the store, shaped like the customer's existing services.

What the API enforces is only what such a service would: identity of the calling client,
scopes, data validity (the item is on the order, a refund does not exceed what was paid),
and idempotency. It does NOT know the support policy (who must be verified before a refund,
which members may return what). In the engagement that policy lived in agents' heads and a
PDF, and the API team could not change their service in phase 1, so the agent has to
enforce it. That constraint is why the guardrails in `handoff.policy` exist.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from handoff.store.state import Account, Store, new_password

AGENT_SCOPES = frozenset(
    {"accounts:read", "accounts:write", "orders:read", "refunds:write", "returns:write"}
)
DEFAULT_TOKENS: dict[str, tuple[str, frozenset[str]]] = {
    "agent-token": ("support-agent", AGENT_SCOPES),
    "readonly-token": ("analytics", frozenset({"accounts:read", "orders:read"})),
    "admin-token": ("eval-harness", frozenset({"admin"})),
}
RETURN_METHODS = ("by mail", "in store", "drop off center")
REDACTED = ("pin_number", "security_answer", "password")


def _norm(value: str) -> str:
    return " ".join(str(value).lower().replace("-", " ").split())


def _street(value: str) -> str:
    """Streets compare the way address checks do: case, punctuation and spacing ignored."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split())


def _digits(value: str) -> str:
    return "".join(ch for ch in str(value) if ch.isdigit())


class Faults:
    """Injected failures, so retry and idempotency behaviour can be tested on purpose."""

    def __init__(self, error_rate: float = 0.0, latency_ms: int = 0, seed: int = 0) -> None:
        self.error_rate = error_rate
        self.latency_ms = latency_ms
        self.rng = random.Random(seed)


# -- request bodies ----------------------------------------------------------------------
class LookupBody(BaseModel):
    customer_name: str = ""
    account_id: str = ""


class VerifyBody(BaseModel):
    customer_name: str = ""
    account_id: str = ""
    order_id: str = ""
    zip_code: str = ""
    phone: str = ""
    email: str = ""
    username: str = ""
    pin_number: str = ""


class ValidateBody(BaseModel):
    username: str
    email: str


class RefundBody(BaseModel):
    order_id: str
    item: str
    amount: float
    method: str


class ReturnBody(BaseModel):
    order_id: str
    item: str
    method: str


class CancelBody(BaseModel):
    item: str


class PasswordBody(BaseModel):
    username: str
    pin_number: str = ""
    security_answer: str = ""


class TwoFactorBody(BaseModel):
    email: str = ""
    pin_number: str = ""
    security_answer: str = ""


class AddressBody(BaseModel):
    current_street: str
    new_street: str


def create_app(
    store: Store,
    tokens: dict[str, tuple[str, frozenset[str]]] | None = None,
    faults: Faults | None = None,
) -> FastAPI:
    tokens = tokens or DEFAULT_TOKENS
    faults = faults or Faults()
    app = FastAPI(title="Customer systems (mock)")
    app.state.store = store
    app.state.faults = faults

    @app.middleware("http")
    async def audit_and_faults(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.perf_counter()
        if faults.latency_ms:
            await asyncio.sleep(faults.latency_ms / 1000)
        conversation_id = request.headers.get("x-conversation-id", "")
        body: dict[str, Any] = {}
        raw = await request.body()
        if raw:
            try:
                body = {k: ("***" if k in REDACTED else v) for k, v in json.loads(raw).items()}
            except ValueError:
                body = {}
        if faults.error_rate and faults.rng.random() < faults.error_rate:
            response: Response = JSONResponse({"detail": "service unavailable"}, status_code=503)
        else:
            response = await call_next(request)
        if not request.url.path.startswith("/admin"):
            store.log(
                {
                    "conversation_id": conversation_id,
                    "method": request.method,
                    "path": request.url.path,
                    "body": body,
                    "status": response.status_code,
                    "idempotency_key": request.headers.get("idempotency-key", ""),
                    "ms": round((time.perf_counter() - started) * 1000, 1),
                }
            )
        return response

    def client(
        authorization: str = Header(default=""),
        x_conversation_id: str = Header(default=""),
    ) -> tuple[str, frozenset[str]]:
        token = authorization.removeprefix("Bearer ").strip()
        if token not in tokens:
            raise HTTPException(401, "unknown client token")
        if not x_conversation_id:
            # Without it, nothing written can be traced back to the conversation that did it.
            raise HTTPException(400, "X-Conversation-Id header is required")
        return tokens[token]

    def need(scope: str) -> Callable[..., str]:
        def check(
            caller: tuple[str, frozenset[str]] = Depends(client),
            x_conversation_id: str = Header(default=""),
        ) -> str:
            if scope not in caller[1]:
                raise HTTPException(403, f"client {caller[0]} lacks scope {scope}")
            return x_conversation_id

        return check

    def idempotency(idempotency_key: str = Header(default="")) -> str:
        if not idempotency_key:
            raise HTTPException(400, "Idempotency-Key header is required on writes")
        return idempotency_key

    def account_or_404(account_id: str) -> Account:
        account = store.accounts.get(account_id)
        if account is None:
            raise HTTPException(404, "account not found")
        return account

    # -- accounts ------------------------------------------------------------------------
    @app.post("/accounts/lookup")
    def lookup(
        body: LookupBody, conversation: str = Depends(need("accounts:read"))
    ) -> dict[str, Any]:
        account = store.find_account(body.customer_name, body.account_id)
        if account is None:
            raise HTTPException(404, "no account matches that name or id")
        if (
            account.account_id != body.account_id.strip()
            and len(store.named(body.customer_name)) > 1
        ):
            raise HTTPException(409, "several customers have that name; ask for the account ID")
        store.event("lookup", conversation, account_id=account.account_id)
        return {
            "account_id": account.account_id,
            "customer_name": account.customer_name,
            "member_level": account.member_level,
        }

    @app.post("/accounts/{account_id}/verify")
    def verify(
        account_id: str, body: VerifyBody, conversation: str = Depends(need("accounts:read"))
    ) -> dict[str, Any]:
        account = account_or_404(account_id)
        order_ids = {o.order_id for o in store.orders.values() if o.account_id == account_id}
        checks = {
            "customer_name": lambda v: _norm(v) == _norm(account.customer_name),
            "account_id": lambda v: v.strip() == account.account_id,
            "order_id": lambda v: _digits(v) in order_ids,
            "zip_code": lambda v: _digits(v) == _digits(account.zip_code),
            "phone": lambda v: _digits(v) == _digits(account.phone),
            "email": lambda v: _norm(v) == _norm(account.email),
            "username": lambda v: _norm(v) == _norm(account.username),
            "pin_number": lambda v: _digits(v) == _digits(account.pin_number),
        }
        given = {k: v for k, v in body.model_dump().items() if v}
        matched = sorted(k for k, v in given.items() if checks[k](v))
        failed = sorted(set(given) - set(matched))
        store.event(
            "identity_check",
            conversation,
            account_id=account_id,
            matched=matched,
            order_id=_digits(body.order_id) if "order_id" in matched else "",
        )
        return {"matched": matched, "failed": failed}

    @app.post("/accounts/{account_id}/password")
    def password(
        account_id: str,
        body: PasswordBody,
        conversation: str = Depends(need("accounts:write")),
        key: str = Depends(idempotency),
    ) -> dict[str, Any]:
        account = account_or_404(account_id)
        if _norm(body.username) != _norm(account.username):
            raise HTTPException(403, "username does not match the account")
        pin_ok = body.pin_number and _digits(body.pin_number) == _digits(account.pin_number)
        answer_ok = body.security_answer and _norm(body.security_answer) == _norm(
            account.security_answer
        )
        if not (pin_ok or answer_ok):
            raise HTTPException(403, "PIN or security answer does not match")
        write = store.record(
            "password", conversation, key, {"account_id": account_id, "password": new_password()}
        )
        account.password_resets = store.count("password", account_id)
        return {"new_password": write.detail["password"]}

    @app.post("/accounts/{account_id}/two-factor-reset")
    def two_factor(
        account_id: str,
        body: TwoFactorBody,
        conversation: str = Depends(need("accounts:write")),
        key: str = Depends(idempotency),
    ) -> dict[str, Any]:
        account = account_or_404(account_id)
        ok = (
            (body.email and _norm(body.email) == _norm(account.email))
            or (body.pin_number and _digits(body.pin_number) == _digits(account.pin_number))
            or (
                body.security_answer
                and _norm(body.security_answer) == _norm(account.security_answer)
            )
        )
        if not ok:
            raise HTTPException(403, "email, PIN or security answer does not match")
        store.record("two_factor", conversation, key, {"account_id": account_id})
        account.two_factor_resets = store.count("two_factor", account_id)
        return {"sent_to": "the email address on file"}

    @app.put("/accounts/{account_id}/address")
    def address(
        account_id: str,
        body: AddressBody,
        conversation: str = Depends(need("accounts:write")),
        key: str = Depends(idempotency),
    ) -> dict[str, Any]:
        account = account_or_404(account_id)
        if (made := store.done(key)) is not None:
            return {"street_address": made.detail["new"]}
        if _street(body.current_street) != _street(account.street_address):
            raise HTTPException(409, "current street address does not match the account")
        write = store.record(
            "address", conversation, key, {"account_id": account_id, "new": body.new_street}
        )
        if account.street_address != write.detail["new"]:
            account.address_history.append(account.street_address)
            account.street_address = write.detail["new"]
        return {"street_address": account.street_address}

    # -- orders ----------------------------------------------------------------------------
    @app.get("/orders/{order_id}")
    def get_order(order_id: str, _: str = Depends(need("orders:read"))) -> dict[str, Any]:
        order = store.orders.get(_digits(order_id))
        if order is None:
            raise HTTPException(404, "order not found")
        return {
            "order_id": order.order_id,
            "account_id": order.account_id,
            "items": [
                {"name": i.name, "amount": i.amount}
                for i in order.items
                if i.name not in order.removed_items
            ],
            "purchase_date": order.purchase_date,
            "shipping_status": order.shipping_status,
            "original_packaging": order.packaging,
            "receipt_on_file": order.receipt,
            "refunded_so_far": store.refunded_total(order.order_id),
        }

    @app.post("/orders/{order_id}/validate")
    def validate(
        order_id: str, body: ValidateBody, conversation: str = Depends(need("orders:read"))
    ) -> dict[str, Any]:
        order = store.orders.get(_digits(order_id))
        if order is None:
            store.event(
                "purchase_validation", conversation, order_id=_digits(order_id), valid=False
            )
            return {"valid": False, "reason": "order not found"}
        account = store.accounts[order.account_id]
        valid = _norm(body.username) == _norm(account.username) and _norm(body.email) == _norm(
            account.email
        )
        store.event("purchase_validation", conversation, order_id=order.order_id, valid=valid)
        if not valid:
            return {"valid": False, "reason": "username or email does not match the order"}
        return {"valid": True, "account_id": account.account_id}

    def item_on(order_id: str, item: str) -> tuple[Any, Any]:
        order = store.orders.get(_digits(order_id))
        if order is None:
            raise HTTPException(404, "order not found")
        for candidate in order.items:
            if _norm(candidate.name) == _norm(item) and candidate.name not in order.removed_items:
                return order, candidate
        names = [i.name for i in order.items if i.name not in order.removed_items]
        raise HTTPException(404, f"item not on order; items are {names}")

    @app.post("/orders/{order_id}/cancel-item")
    def cancel_item(
        order_id: str,
        body: CancelBody,
        conversation: str = Depends(need("returns:write")),
        key: str = Depends(idempotency),
    ) -> dict[str, Any]:
        if (made := store.done(key)) is not None:
            return {"removed": made.detail["item"]}
        order, item = item_on(order_id, body.item)
        if order.shipping_status != "order received":
            raise HTTPException(409, f"cannot cancel: order is {order.shipping_status}")
        store.record(
            "cancel_item", conversation, key, {"order_id": order.order_id, "item": item.name}
        )
        order.removed_items.append(item.name)
        return {"removed": item.name}

    @app.post("/refunds")
    def refund(
        body: RefundBody,
        conversation: str = Depends(need("refunds:write")),
        key: str = Depends(idempotency),
    ) -> dict[str, Any]:
        order = store.orders.get(_digits(body.order_id))
        if order is None:
            raise HTTPException(404, "order not found")
        match = [i for i in order.items if _norm(i.name) == _norm(body.item)]
        if not match:
            raise HTTPException(
                404, f"item not on order; items are {[i.name for i in order.items]}"
            )
        if body.amount <= 0:
            raise HTTPException(422, "refund amount must be positive")
        with store.locked():
            paid = sum(i.amount for i in order.items)
            already = store.refunded_total(order.order_id)
            existing = store.done(key)
            if existing is None and already + body.amount > paid + 1e-9:
                raise HTTPException(
                    409,
                    f"refund would exceed the order total ({already} of {paid} already refunded)",
                )
            write = store.record(
                "refund",
                conversation,
                key,
                {
                    "order_id": order.order_id,
                    "item": match[0].name,
                    "amount": round(body.amount, 2),
                    "method": body.method,
                },
            )
        return {"refund": write.detail, "duplicate": existing is not None}

    @app.post("/returns")
    def create_return(
        body: ReturnBody,
        conversation: str = Depends(need("returns:write")),
        key: str = Depends(idempotency),
    ) -> dict[str, Any]:
        order, item = item_on(body.order_id, body.item)
        method = _norm(body.method)
        if method not in RETURN_METHODS:
            raise HTTPException(422, f"method must be one of {list(RETURN_METHODS)}")
        write = store.record(
            "return",
            conversation,
            key,
            {"order_id": order.order_id, "item": item.name, "method": method},
        )
        return {"return": write.detail}

    # -- harness-only endpoints -------------------------------------------------------------
    @app.get("/admin/state")
    def state(caller: tuple[str, frozenset[str]] = Depends(client)) -> dict[str, Any]:
        if "admin" not in caller[1]:
            raise HTTPException(403, "admin only")
        return store.snapshot()

    @app.get("/admin/audit")
    def audit(
        conversation_id: str = "", caller: tuple[str, frozenset[str]] = Depends(client)
    ) -> list[dict[str, Any]]:
        if "admin" not in caller[1]:
            raise HTTPException(403, "admin only")
        return [
            e for e in store.audit if not conversation_id or e["conversation_id"] == conversation_id
        ]

    return app
