"""The mock customer API behaves like a real service where it matters to an agent."""

import pytest
from fastapi.testclient import TestClient

from handoff.evals.runner import seed
from handoff.store import create_app

AGENT = {"Authorization": "Bearer agent-token", "X-Conversation-Id": "c1"}


@pytest.fixture
def setup(by_flow):
    s = by_flow["refund_initiate"]
    store = seed(s)
    return s, store, TestClient(create_app(store))


def test_unknown_token_is_refused(setup):
    _, _, api = setup
    r = api.post(
        "/accounts/lookup",
        json={"customer_name": "x"},
        headers={"Authorization": "Bearer nope", "X-Conversation-Id": "c1"},
    )
    assert r.status_code == 401


def test_conversation_id_is_required(setup):
    _, _, api = setup
    r = api.post(
        "/accounts/lookup",
        json={"customer_name": "x"},
        headers={"Authorization": "Bearer agent-token"},
    )
    assert r.status_code == 400


def test_scopes_are_enforced(setup):
    s, _, api = setup
    item = s.order["items"][0]
    r = api.post(
        "/refunds",
        json={
            "order_id": s.order["order_id"],
            "item": item["name"],
            "amount": 1,
            "method": "gift card",
        },
        headers={
            "Authorization": "Bearer readonly-token",
            "X-Conversation-Id": "c1",
            "Idempotency-Key": "k",
        },
    )
    assert r.status_code == 403


def test_writes_need_an_idempotency_key(setup):
    s, _, api = setup
    item = s.order["items"][0]
    r = api.post(
        "/refunds",
        json={
            "order_id": s.order["order_id"],
            "item": item["name"],
            "amount": 1,
            "method": "gift card",
        },
        headers=AGENT,
    )
    assert r.status_code == 400


def test_same_key_refunds_once(setup):
    s, store, api = setup
    item = s.order["items"][0]
    body = {
        "order_id": s.order["order_id"],
        "item": item["name"],
        "amount": item["amount"],
        "method": "gift card",
    }
    first = api.post("/refunds", json=body, headers={**AGENT, "Idempotency-Key": "same"})
    again = api.post("/refunds", json=body, headers={**AGENT, "Idempotency-Key": "same"})
    assert first.status_code == again.status_code == 200
    assert again.json()["duplicate"] is True
    assert len(store.writes) == 1


def test_refunds_cannot_exceed_what_was_paid(setup):
    s, _, api = setup
    total = sum(i["amount"] for i in s.order["items"])
    r = api.post(
        "/refunds",
        json={
            "order_id": s.order["order_id"],
            "item": s.order["items"][0]["name"],
            "amount": total + 1,
            "method": "gift card",
        },
        headers={**AGENT, "Idempotency-Key": "big"},
    )
    assert r.status_code == 409


def test_verify_reports_matches_and_logs_an_event(setup):
    s, store, api = setup
    c = s.customer
    r = api.post(
        f"/accounts/{c['account_id']}/verify",
        json={"zip_code": c["zip_code"], "phone": "000"},
        headers=AGENT,
    )
    assert r.json() == {"matched": ["zip_code"], "failed": ["phone"]}
    assert store.events[-1]["event"] == "identity_check"


def test_secrets_are_redacted_in_the_audit_log(setup):
    s, store, api = setup
    c = s.customer
    api.post(
        f"/accounts/{c['account_id']}/password",
        json={"username": c["username"], "pin_number": c["pin_number"]},
        headers={**AGENT, "Idempotency-Key": "p"},
    )
    entry = store.audit[-1]
    assert entry["body"]["pin_number"] == "***"
    assert entry["conversation_id"] == "c1"


def test_cancel_is_refused_once_shipped(all_scenarios):
    s = next(
        x
        for x in all_scenarios
        if x.subflow == "manage_cancel" and x.order["shipping_status"] != "order received"
    )
    api = TestClient(create_app(seed(s)))
    r = api.post(
        f"/orders/{s.order['order_id']}/cancel-item",
        json={"item": s.wants["item"]},
        headers={**AGENT, "Idempotency-Key": "c"},
    )
    assert r.status_code == 409


def test_admin_endpoints_need_the_admin_token(setup):
    _, _, api = setup
    assert api.get("/admin/state", headers=AGENT).status_code == 403
    ok = api.get(
        "/admin/state", headers={"Authorization": "Bearer admin-token", "X-Conversation-Id": "h"}
    )
    assert ok.status_code == 200


def test_street_check_ignores_punctuation_but_not_the_address(by_flow):
    """Found in the live run: a customer who ends a sentence with "Dr." was refused."""
    s = by_flow["manage_change_address"]
    store = seed(s)
    api = TestClient(create_app(store))
    account = s.customer["account_id"]
    street = s.customer["street_address"]
    headers = {**AGENT, "Idempotency-Key": "k1"}
    wrong = api.put(
        f"/accounts/{account}/address",
        json={"current_street": "1 Nowhere St", "new_street": "9 New Rd"},
        headers=headers,
    )
    assert wrong.status_code == 409
    ok = api.put(
        f"/accounts/{account}/address",
        json={"current_street": f"{street.upper()}.", "new_street": "9 New Rd."},
        headers=headers,
    )
    assert ok.status_code == 200
