"""The Cloud Run entry point, driven by the oracle so it needs no model or network."""

import httpx
from fastapi.testclient import TestClient

from handoff.client import CustomerApi
from handoff.evals.oracle import OracleLlm
from handoff.evals.runner import seed
from handoff.server import create_server
from handoff.store import create_app


def test_chat_runs_the_production_agent_end_to_end(by_flow):
    s = by_flow["reset_2fa"]
    store = seed(s)
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)))
    web = TestClient(create_server(OracleLlm(model="oracle", scenario=s), api))
    assert web.get("/healthz").json() == {"status": "ok"}
    assert "Support chat" in web.get("/").text
    first = web.post("/chat", json={"message": s.opening}).json()
    assert first["tool_calls"] == ["transfer_to_agent", "pull_up_account"]
    assert "email address" in first["reply"] and store.writes == []
    said = {"message": f"It's {s.customer['email']}", "session_id": first["session_id"]}
    second = web.post("/chat", json=said).json()
    assert second["tool_calls"] == ["send_two_factor_reset"]
    assert "anything else" in second["reply"]
    again = web.post("/chat", json={"message": "No thanks", "session_id": first["session_id"]})
    assert "Goodbye" in again.json()["reply"]
    assert [w.kind for w in store.writes] == ["two_factor"]
    assert web.post("/chat", json={"message": "hi", "session_id": "nope"}).status_code == 404
