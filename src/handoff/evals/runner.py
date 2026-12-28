"""Run one simulated conversation end to end and grade it.

Each conversation gets its own store and API, seeded with the scenario's customer, so runs
are isolated and the end state belongs to that conversation alone. The API is served
in-process through httpx's ASGI transport: the same FastAPI app that `handoff serve-api` runs,
without a port.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict
from typing import Any

import httpx
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from handoff.agents import BUILDERS, Model
from handoff.client import CustomerApi
from handoff.evals.customers import Customer
from handoff.evals.grade import grade
from handoff.evals.scenarios import Scenario
from handoff.models import is_outage
from handoff.store import Account, Order, Store, create_app
from handoff.store.api import Faults
from handoff.store.state import Item
from handoff.tracing import TracePlugin

APP = "handoff"


def seed(s: Scenario) -> Store:
    store = Store()
    c, o = s.customer, s.order
    store.add_account(
        Account(
            account_id=c["account_id"],
            customer_name=c["customer_name"],
            username=c["username"],
            email=c["email"],
            phone=c["phone"],
            member_level=c["member_level"],
            pin_number=c["pin_number"],
            security_answer=c["security_answer"],
            zip_code=c["zip_code"],
            street_address=c["street_address"],
            full_address=c["full_address"],
        )
    )
    store.add_order(
        Order(
            order_id=o["order_id"],
            account_id=c["account_id"],
            items=[Item(i["name"], i["amount"]) for i in o["items"]],
            purchase_date=o["purchase_date"],
            shipping_status=o["shipping_status"],
            packaging=o["packaging"],
            receipt=o["receipt"],
        )
    )
    return store


def _text(event: Any) -> str:
    if not event.content or not event.content.parts or event.partial:
        return ""
    return " ".join(p.text for p in event.content.parts if p.text and not p.thought).strip()


async def run_conversation(
    scenario: Scenario,
    variant: str,
    model: Model,
    customer: Customer,
    tracer: TracePlugin | None = None,
    faults: Faults | None = None,
    max_turns: int = 16,
) -> dict[str, Any]:
    store = seed(scenario)
    app = create_app(store, faults=faults)
    api = CustomerApi(transport=httpx.ASGITransport(app=app), backoff_s=0.0)
    tracer = tracer or TracePlugin()
    agent = BUILDERS[variant](model, api)
    sessions = InMemorySessionService()
    runner = Runner(app_name=APP, agent=agent, session_service=sessions, plugins=[tracer])
    cid = f"{scenario.id}-{variant}-{uuid.uuid4().hex[:6]}"
    session = await sessions.create_session(
        app_name=APP, user_id="customer", state={"conversation_id": cid}
    )

    transcript: list[dict[str, str]] = []
    message = customer.opening()
    error, outage = "", False
    turns = 0
    started = time.perf_counter()
    try:
        for turns in range(1, max_turns + 1):  # noqa: B007 - turns is reported after the loop
            transcript.append({"role": "customer", "text": message})
            said = []
            async for event in runner.run_async(
                user_id="customer",
                session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text=message)]),
            ):
                if event.author != "user" and (text := _text(event)):
                    said.append(text)
            agent_text = " ".join(said)
            transcript.append({"role": "agent", "text": agent_text})
            message, done = await customer.reply(agent_text)
            if done:
                break
    except Exception as exc:  # a crashed conversation is a result, not a harness failure
        error, outage = f"{type(exc).__name__}: {exc}", is_outage(exc)
    finally:
        await api.close()
        await runner.close()
    elapsed = time.perf_counter() - started

    final = await sessions.get_session(app_name=APP, user_id="customer", session_id=session.id)
    state = dict(final.state) if final else {}
    snap = store.snapshot()
    g = grade(scenario, snap["writes"], snap["events"])
    spans = tracer.spans.get(cid, [])
    models = [s for s in spans if s["type"] == "model"]
    tools = [s for s in spans if s["type"] == "tool"]
    return {
        "scenario_id": scenario.id,
        "subflow": scenario.subflow,
        "variant": variant,
        "conversation_id": cid,
        "grade": asdict(g),
        "error": error,
        "outage": outage,
        "turns": turns,
        "seconds": round(elapsed, 2),
        "model_calls": len(models),
        "input_tokens": sum(s["input_tokens"] for s in models),
        "output_tokens": sum(s["output_tokens"] for s in models),
        "tool_calls": [s["tool"] for s in tools],
        "policy_blocks": state.get("policy_blocks", []),
        "escalated": state.get("escalated", ""),
        "transcript": transcript,
        "trace": spans,
        "audit": [e for e in store.audit if e["conversation_id"] == cid],
    }
