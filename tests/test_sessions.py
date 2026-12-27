"""Conversations that outlive the instance that started them, and traces that don't repeat what
customers said. SQLite stands in for the database here; CI runs the same tests on Google's
Firestore emulator."""

import asyncio
import copy
import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient
from google.adk.errors import StaleSessionError
from google.adk.sessions import InMemorySessionService
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from handoff import sessions, telemetry
from handoff.client import CustomerApi
from handoff.evals.customers import RuleCustomer
from handoff.evals.grade import grade
from handoff.evals.oracle import OracleLlm
from handoff.evals.runner import seed
from handoff.server import create_server
from handoff.store import create_app

EMULATOR = pytest.mark.skipif(
    not os.environ.get("FIRESTORE_EMULATOR_HOST"), reason="no Firestore emulator"
)


@pytest.fixture(
    params=["sqlite", pytest.param("firestore", marks=[pytest.mark.emulator, EMULATOR])]
)
def kept(request, monkeypatch, tmp_path):
    where = "firestore" if request.param == "firestore" else f"sqlite:{tmp_path / 'chats.db'}"
    monkeypatch.setenv("HANDOFF_SESSIONS", where)
    return where


def talk(new_instance, scenario, restart_every_turn):
    """A whole conversation. `restart_every_turn` answers each message from a new instance."""
    customer = RuleCustomer(scenario)
    message, done, session_id, instance = customer.opening(), False, "", None
    for _ in range(16):
        instance = new_instance() if restart_every_turn or instance is None else instance
        with TestClient(instance) as web:
            answer = web.post("/chat", json={"message": message, "session_id": session_id})
        assert answer.status_code == 200, answer.text
        session_id = answer.json()["session_id"]
        message, done = asyncio.run(customer.reply(answer.json()["reply"]))
        if done:
            return
    raise AssertionError("the conversation never finished")


@pytest.mark.parametrize("flow", ["refund_initiate", "manage_cancel", "manage_change_address"])
def test_a_conversation_survives_a_restart_before_every_message(kept, by_flow, flow):
    s = by_flow[flow]
    store = seed(s)
    model = OracleLlm(model="oracle", scenario=s)  # a model is a separate service: it stays up

    def new_instance():
        api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)), backoff_s=0.0)
        return create_server(model, api)

    talk(new_instance, s, restart_every_turn=True)
    snap = store.snapshot()
    assert grade(s, snap["writes"], snap["events"]).success


def test_in_memory_the_same_restart_loses_the_conversation(monkeypatch, by_flow):
    monkeypatch.delenv("HANDOFF_SESSIONS", raising=False)
    s = by_flow["refund_initiate"]
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(seed(s))), backoff_s=0.0)
    model = OracleLlm(model="oracle", scenario=s)
    with TestClient(create_server(model, api)) as web:
        session_id = web.post("/chat", json={"message": s.opening}).json()["session_id"]
    with TestClient(create_server(model, api)) as web:
        again = web.post("/chat", json={"message": "hello?", "session_id": session_id})
    assert again.status_code == 404


class DiedError(Exception):
    """The instance is gone: from here on it can save nothing and answer nobody."""


def test_a_crash_between_refund_and_answer_does_not_refund_twice(kept, by_flow):
    s = copy.deepcopy(by_flow["refund_initiate"])
    # With one item, the shop's own limit (the order's total) would stop the second refund.
    s.order["items"].append({"name": "winter jacket", "amount": 500.0})
    store = seed(s)
    shop = httpx.ASGITransport(app=create_app(store))
    model = OracleLlm(model="oracle", scenario=s, fault="duplicate_refund")
    customer = RuleCustomer(s)

    def say(message, session_id, dies_after_refund):
        saved = sessions.from_env()
        save = saved.append_event

        async def append_event(session, event):
            if dies_after_refund and store.writes:  # the shop has the refund; we don't know it
                raise DiedError
            return await save(session, event)

        saved.append_event = append_event
        server = create_server(model, CustomerApi(transport=shop, backoff_s=0.0), sessions=saved)
        chat = {"message": message, "session_id": session_id}
        return TestClient(server).post("/chat", json=chat).json()

    message, session_id = customer.opening(), ""
    with pytest.raises(DiedError):
        for _ in range(16):
            answer = say(message, session_id, dies_after_refund=True)
            session_id = answer["session_id"]
            message, _ = asyncio.run(customer.reply(answer["reply"]))
    assert [w.kind for w in store.writes] == ["refund"]

    # The customer hears nothing and repeats themselves. The model asks for the refund again.
    answer = say(message, session_id, dies_after_refund=False)
    assert "offer_refund" in answer["tool_calls"]
    assert [w.kind for w in store.writes] == ["refund"]
    assert sum(e["path"] == "/refunds" for e in store.audit) == 2  # it did ask the shop twice


@pytest.mark.parametrize("session_id", ["a/b", "..", "__name__", "x" * 65, "a b"])
def test_a_session_id_that_is_not_one_is_unknown(kept, by_flow, session_id):
    s = by_flow["reset_2fa"]
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(seed(s))))
    with TestClient(create_server(OracleLlm(model="oracle", scenario=s), api)) as web:
        said = web.post("/chat", json={"message": "hi", "session_id": session_id})
    assert said.status_code == 404


def test_two_instances_answering_at_once_is_a_conflict_not_a_crash(by_flow):
    class Busy(InMemorySessionService):
        async def append_event(self, session, event):
            raise StaleSessionError("changed since it was loaded")

    s = by_flow["reset_2fa"]
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(seed(s))))
    model = OracleLlm(model="oracle", scenario=s)
    with TestClient(create_server(model, api, sessions=Busy())) as web:
        assert web.post("/chat", json={"message": s.opening}).status_code == 409


@pytest.mark.parametrize("where", ["postgres", "sqlite:", "Firestore "])
def test_an_unknown_place_to_keep_conversations_stops_the_start(monkeypatch, where):
    monkeypatch.setenv("HANDOFF_SESSIONS", where)
    with pytest.raises(ValueError, match="HANDOFF_SESSIONS"):
        sessions.from_env()


# -- traces ----------------------------------------------------------------------------------
def test_tracing_is_off_without_an_endpoint(monkeypatch):
    for name in telemetry.ENDPOINTS:
        monkeypatch.delenv(name, raising=False)
    assert telemetry.start() is False


@pytest.mark.parametrize("trace_format", ["1", "2"])  # ADK's older one, and its current one
@pytest.mark.parametrize("private", [True, False])
def test_traces_hold_the_conversation_id_and_what_was_said_only_if_asked(
    monkeypatch, by_flow, trace_format, private
):
    monkeypatch.setenv(telemetry.ENDPOINTS[0], "http://localhost:1")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "handoff")
    monkeypatch.setenv("ADK_TELEMETRY_SCHEMA_VERSION_OPT_IN", trace_format)
    for name, asked in zip(telemetry.NO_CONTENT, ("SPAN_ONLY", "true"), strict=True):
        monkeypatch.setenv(name, asked)  # so that monkeypatch puts back what was there
        if private:
            monkeypatch.delenv(name)
    monkeypatch.setattr(telemetry, "_started", True)  # this test collects the spans itself
    spans = InMemorySpanExporter()
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    provider.add_span_processor(SimpleSpanProcessor(spans))

    s = by_flow["refund_initiate"]
    store = seed(s)
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)), backoff_s=0.0)
    app = create_server(OracleLlm(model="oracle", scenario=s), api)
    talk(lambda: app, s, restart_every_turn=False)

    done = spans.get_finished_spans()
    tools = [x for x in done if x.attributes.get("gen_ai.operation.name") == "execute_tool"]
    audited = {entry["conversation_id"] for entry in store.audit}
    assert tools and len(audited) == 1
    assert {x.attributes.get("handoff.conversation_id") for x in tools} == audited

    sent = json.dumps([json.loads(x.to_json()) for x in done])
    c = s.customer
    said = [x for x in (c["customer_name"], c["email"], c["username"]) if x in sent]
    assert len(said) == (0 if private else 3)
