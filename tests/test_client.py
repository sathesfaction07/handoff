"""Retries, idempotency keys and error shaping in the agent's API client."""

import asyncio

import httpx

from handoff.client import CustomerApi, idempotency_key


def _api(handler):
    return CustomerApi(transport=httpx.MockTransport(handler), backoff_s=0.0)


def test_retries_503_then_succeeds():
    calls = []

    def handler(request):
        calls.append(request.headers.get("idempotency-key"))
        return httpx.Response(503 if len(calls) < 3 else 200, json={"ok": True})

    result = asyncio.run(_api(handler).call("POST", "/refunds", "c1", {"amount": 5}))
    assert result.ok and result.attempts == 3
    assert len(set(calls)) == 1  # every retry carries the same key


def test_does_not_retry_client_errors():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404, json={"detail": "order not found"})

    result = asyncio.run(_api(handler).call("GET", "/orders/1", "c1"))
    assert len(calls) == 1
    assert result.for_model() == {"error": "order not found", "status": 404}


def test_gives_up_after_the_retry_budget():
    result = asyncio.run(_api(lambda r: httpx.Response(503, json={})).call("GET", "/x", "c1"))
    assert result.status == 503 and result.attempts == 4


def test_reads_get_no_idempotency_key():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(200, json={})

    asyncio.run(_api(handler).call("POST", "/accounts/lookup", "c9", {"customer_name": "a"}))
    assert "idempotency-key" not in seen
    assert seen["x-conversation-id"] == "c9"


def test_key_depends_on_conversation_and_body():
    a = idempotency_key("c1", "POST", "/refunds", {"amount": 5, "item": "x"})
    assert a == idempotency_key("c1", "POST", "/refunds", {"item": "x", "amount": 5})
    assert a != idempotency_key("c2", "POST", "/refunds", {"amount": 5, "item": "x"})
    assert a != idempotency_key("c1", "POST", "/refunds", {"amount": 6, "item": "x"})
