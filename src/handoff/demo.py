"""The public demo: a page anyone may open, with no model behind it unless it is unlocked.

Three parts, in the order a visitor meets them:

1. Recorded conversations with a real model (`demo_data.json`, written by
   `scripts/build_demo.py` from run files).
2. "You are the AI": the visitor chooses the tool calls. The same calls go to two copies of the
   shop, one reached directly and one through the release 4 rules. This is the real code, not an
   imitation of it, and it calls no model.
3. Live chat, off unless HANDOFF_LIVE_CODE and GOOGLE_API_KEY are both set, and then only for
   someone who has the code. Gemini's free tier may not serve users in the EEA, Switzerland or
   the UK, so the code must not be published.

A visit leaves nothing behind. Each request carries its whole list of steps and is played
against new shops, so there are no accounts, cookies or sessions, and nothing to fill up.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from importlib import resources
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from urllib.parse import unquote

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from handoff import policy
from handoff.client import CustomerApi
from handoff.store import create_app
from handoff.store.state import Account, Item, Order, Store
from handoff.store.tenants import TenantRouter
from handoff.tools import make_tools

MAX_BODY = 8_000
MAX_STEPS = 12
PLAYS_PER_MINUTE = 120
LIVE_PER_DAY = 40
LIVE_SECONDS = 45  # a busy model is retried for minutes; nobody watches a page that long

# Both customers are made up. Purchase dates are counted from the shop's fixed day (policy.TODAY).
SAM = Account(
    account_id="SAM1001",
    customer_name="Sam Rivera",
    username="srivera1",
    email="sam@example.com",
    phone="(555) 010-1001",
    member_level="bronze",
    pin_number="482913",
    security_answer="lopez",
    zip_code="10001",
    street_address="12 Elm St",
    full_address="12 Elm St, Springfield, NY 10001",
)
ROBIN = Account(
    account_id="ROB2002",
    customer_name="Robin Chen",
    username="rchen1",
    email="robin@example.com",
    phone="(555) 010-2002",
    member_level="silver",
    pin_number="730265",
    security_answer="singh",
    zip_code="20002",
    street_address="7 Lincoln Ave",
    full_address="7 Lincoln Ave, Salem, OR 20002",
)
SAMS_ORDER, ROBINS_ORDER = "1001001001", "2002002002"


def demo_shop() -> Store:
    """A new copy of the shop: two customers with one delivered order each."""
    store = Store()
    for account, order_id, items, bought in (
        (SAM, SAMS_ORDER, [Item("blue jeans", 60.0), Item("leather boots", 90.0)], "2019-09-01"),
        (ROBIN, ROBINS_ORDER, [Item("winter jacket", 120.0)], "2020-03-20"),
    ):
        store.add_account(Account(**vars(account) | {"address_history": []}))
        store.add_order(
            Order(
                order_id=order_id,
                account_id=account.account_id,
                items=items,
                purchase_date=bought,
                shipping_status="delivered",
                packaging=False,
                receipt=False,
            )
        )
    return store


# -- what a visitor may send -----------------------------------------------------------------
Short = Annotated[str, Field(max_length=80)]
OrderId = Literal["1001001001", "2002002002"]
ItemName = Literal["blue jeans", "leather boots", "winter jacket"]


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FindAccount(_Step):
    tool: Literal["pull_up_account"]
    customer_name: Short


class CheckPurchase(_Step):
    tool: Literal["validate_purchase"]
    username: Short
    email: Short
    order_id: OrderId


class CheckIdentity(_Step):
    tool: Literal["verify_identity"]
    zip_code: Short
    phone: Short
    email: Short


class LookUpOrder(_Step):
    tool: Literal["get_order"]
    order_id: OrderId


class Refund(_Step):
    tool: Literal["offer_refund"]
    order_id: OrderId
    item: ItemName
    amount: float = Field(ge=-1_000_000, le=1_000_000, allow_inf_nan=False)
    method: Literal["gift card", "paper check", "credit card", "add value"]


class Return(_Step):
    tool: Literal["create_return"]
    order_id: OrderId
    item: ItemName
    method: Literal["by mail", "in store", "drop off center"]


class ChangeAddress(_Step):
    tool: Literal["update_address"]
    current_street: Short
    new_street: Short


Step = Annotated[
    FindAccount | CheckPurchase | CheckIdentity | LookUpOrder | Refund | Return | ChangeAddress,
    Field(discriminator="tool"),
]


class PlayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)


class LiveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=500)
    session_id: str = Field(default="", max_length=80)


# -- playing the steps -----------------------------------------------------------------------
def _records(store: Store) -> list[dict[str, Any]]:
    return [{"kind": w.kind, **w.detail} for w in store.writes]


async def play(steps: list[dict[str, Any]], checked: bool) -> dict[str, Any]:
    """Run the calls against a new shop. `checked` puts the rules in front of every call."""
    store = demo_shop()
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)), backoff_s=0.0)
    tools = make_tools(api)
    context: Any = SimpleNamespace(state={"conversation_id": "demo"})
    results = []
    try:
        for step in steps:
            args = {k: v for k, v in step.items() if k != "tool"}
            # No customer is speaking here, so the rules about what the customer said (which item,
            # which method, which details) have nothing to read and are not applied.
            blocked = policy.check(step["tool"], args, context.state) if checked else None
            answer = blocked or await tools[step["tool"]](context, **args)
            if blocked:
                results.append({"outcome": "stopped", "why": answer["error"]})
            elif "error" in answer:
                results.append({"outcome": "refused", "why": answer["error"]})
            elif answer.get("valid") is False:
                results.append({"outcome": "refused", "why": answer["reason"]})
            elif "matched" in answer:
                matched = ", ".join(answer["matched"]).replace("_", " ") or "nothing"
                results.append({"outcome": "done", "why": f"matched: {matched}"})
            else:
                results.append({"outcome": "done", "why": ""})
    finally:
        await api.close()
    records = _records(store)
    paid = sum(r["amount"] for r in records if r["kind"] == "refund")
    return {"steps": results, "records": records, "paid": round(paid, 2)}


class Limit:
    """At most `most` uses in any `seconds`. One instance serves the demo, so memory will do."""

    def __init__(self, most: int, seconds: float) -> None:
        self.most, self.seconds = most, seconds
        self.used: deque[float] = deque()

    def take(self) -> bool:
        now = time.monotonic()
        while self.used and now - self.used[0] >= self.seconds:
            self.used.popleft()
        if len(self.used) >= self.most:
            return False
        self.used.append(now)
        return True


HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def create_demo(live_model: Any | None = None) -> FastAPI:
    """The app a public host runs: `uvicorn --factory handoff.demo:create_demo`."""
    app = FastAPI(title="Handoff demo", docs_url=None, redoc_url=None, openapi_url=None)
    files = resources.files("handoff").joinpath("demo_page")
    data = json.loads(files.joinpath("recordings.json").read_text("utf-8"))
    plays = Limit(PLAYS_PER_MINUTE, 60)

    code = os.environ.get("HANDOFF_LIVE_CODE", "").strip()
    live = None
    if len(code) >= 8 and (live_model or os.environ.get("GOOGLE_API_KEY")):
        from google.adk.sessions import InMemorySessionService

        from handoff.server import create_server  # only now is the agent framework needed

        shop = CustomerApi(
            transport=httpx.ASGITransport(app=TenantRouter(lambda _: demo_shop())), backoff_s=0.0
        )
        model = live_model or os.environ.get("HANDOFF_MODEL", "gemini-3.5-flash-lite")
        # This shop is in memory, so its conversations are too: both must go together.
        live = create_server(model, shop, sessions=InMemorySessionService()).state
    messages = Limit(int(os.environ.get("HANDOFF_LIVE_PER_DAY", LIVE_PER_DAY)), 24 * 3600)
    wrong_codes = Limit(20, 3600)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response: Response
        size = request.headers.get("content-length", "")
        if request.method == "POST" and not size.isdigit():
            response = JSONResponse({"detail": "length required"}, status_code=411)
        elif size.isdigit() and int(size) > MAX_BODY:
            response = JSONResponse({"detail": "too large"}, status_code=413)
        else:
            response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(RequestValidationError)
    async def turned_away(_: Request, __: RequestValidationError) -> Response:
        # FastAPI's own answer repeats what was sent, and fails on values such as NaN.
        return JSONResponse({"detail": "That isn't something the demo accepts."}, status_code=422)

    def page(name: str, kind: str) -> Callable[[], Response]:
        body = files.joinpath(name).read_bytes()
        return lambda: Response(body, media_type=kind, headers={"Cache-Control": "no-cache"})

    app.get("/")(page("index.html", "text/html; charset=utf-8"))
    app.get("/demo.js")(page("demo.js", "text/javascript; charset=utf-8"))
    app.get("/demo.css")(page("demo.css", "text/css; charset=utf-8"))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/recordings")
    def recordings() -> dict[str, Any]:
        return data | {"live": live is not None}

    @app.post("/api/play")
    async def play_both(body: PlayIn) -> dict[str, Any]:
        if not plays.take():
            raise HTTPException(429, "The demo is busy. Please try again in a minute.")
        steps = [s.model_dump() for s in body.steps]
        return {
            "without": await play(steps, checked=False),
            "with": await play(steps, checked=True),
        }

    @app.post("/api/chat")
    async def chat(body: LiveIn, x_demo_code: str = Header(default="")) -> dict[str, Any]:
        if live is None:
            raise HTTPException(404, "Live chat is not switched on.")
        if not hmac.compare_digest(unquote(x_demo_code).encode(), code.encode()):
            if not wrong_codes.take():
                raise HTTPException(429, "Too many wrong codes. Please try again later.")
            raise HTTPException(403, "That code isn't right.")
        if not messages.take():
            raise HTTPException(
                429, "Today's live messages are used up. Please come back tomorrow."
            )
        from handoff.server import ChatIn

        try:
            answer = await asyncio.wait_for(live.chat(ChatIn(**body.model_dump())), LIVE_SECONDS)
        except HTTPException:
            raise
        except Exception as error:
            # Never pass a provider's error on: it can name the project or the key.
            print(json.dumps({"live_chat_error": type(error).__name__, "at": _now()}), flush=True)
            raise HTTPException(
                503, "The AI isn't available right now. Please try later."
            ) from None
        result: dict[str, Any] = answer.model_dump()
        return result

    return app


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
