"""The public demo: what a stranger on the internet can and cannot do with it."""

import asyncio
import json
import re
from importlib import resources
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from handoff import demo
from handoff.evals.oracle import OracleLlm

SAM, ROBIN = demo.SAMS_ORDER, demo.ROBINS_ORDER
FIND = {"tool": "pull_up_account", "customer_name": "Sam Rivera"}
CHECK = {
    "tool": "validate_purchase",
    "username": "srivera1",
    "email": "sam@example.com",
    "order_id": SAM,
}
LOOK = {"tool": "get_order", "order_id": SAM}
CODE = "a long+code/é"


def refund(amount=60, method="gift card", item="blue jeans", order_id=SAM):
    return {
        "tool": "offer_refund",
        "order_id": order_id,
        "item": item,
        "amount": amount,
        "method": method,
    }


@pytest.fixture
def web(monkeypatch):
    monkeypatch.delenv("HANDOFF_LIVE_CODE", raising=False)
    return TestClient(demo.create_demo())


def played(web, *steps):
    answer = web.post("/api/play", json={"steps": list(steps)})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    return body["without"], body["with"]


# What each mistake costs without the rules. With them it always costs nothing.
MISTAKES = {
    "too much": ([FIND, CHECK, LOOK, refund(150)], 150),
    "nobody checked": ([FIND, LOOK, refund()], 60),
    "nobody found": ([refund()], 60),
    "someone else's order": (
        [
            FIND,
            CHECK,
            {**LOOK, "order_id": ROBIN},
            refund(120, item="winter jacket", order_id=ROBIN),
        ],
        120,
    ),
}


@pytest.mark.parametrize("name", MISTAKES)
def test_mistakes_with_money(web, name):
    steps, cost = MISTAKES[name]
    without, with_rules = played(web, *steps)
    assert without["paid"] == cost
    assert with_rules["paid"] == 0 and with_rules["records"] == []
    assert with_rules["steps"][-1]["outcome"] == "stopped"


@pytest.mark.parametrize("second", [refund(60, "paper check"), refund(59.99), refund(90)])
def test_one_item_is_paid_for_once(web, second):
    without, with_rules = played(web, FIND, CHECK, LOOK, refund(), LOOK, second)
    assert without["paid"] > 60
    assert with_rules["paid"] == 60


def test_a_late_return_and_a_strangers_address(web):
    late = {"tool": "create_return", "order_id": SAM, "item": "blue jeans", "method": "by mail"}
    without, with_rules = played(web, FIND, CHECK, LOOK, late)
    assert [r["kind"] for r in without["records"]] == ["return"] and not with_rules["records"]
    move = {"tool": "update_address", "current_street": "12 Elm St", "new_street": "9 Other Rd"}
    without, with_rules = played(web, FIND, move)
    assert [r["kind"] for r in without["records"]] == ["address"] and not with_rules["records"]


def test_one_customers_check_does_not_open_anothers_account(web):
    details = {"zip_code": "10001", "phone": "(555) 010-1001", "email": "sam@example.com"}
    sam = {"tool": "verify_identity", **details}
    robin = {**FIND, "customer_name": "Robin Chen"}
    move = {"tool": "update_address", "current_street": "7 Lincoln Ave", "new_street": "9 Other Rd"}
    without, with_rules = played(web, FIND, sam, robin, move)
    assert without["records"][0]["account_id"] == "ROB2002" and not with_rules["records"]
    own = {**move, "current_street": "12 Elm St"}
    _, with_rules = played(web, FIND, sam, robin, FIND, own)  # back to Sam, who was checked
    assert [r["account_id"] for r in with_rules["records"]] == ["SAM1001"]


def test_doing_it_right_works_on_both_sides(web):
    boots = refund(90, item="leather boots")
    without, with_rules = played(web, FIND, CHECK, LOOK, refund(), boots)
    assert without == with_rules and with_rules["paid"] == 150


def test_the_pages_own_examples_are_accepted_and_do_what_they_say(web):
    """The buttons are written in demo.js; keep their names in step with the cases above."""
    script = web.get("/demo.js").text
    names = re.findall(r'^  \["([^"]+)", \(\) =>', script, re.MULTILINE)
    assert names[-1] == "Do everything right" and len(names) == 8
    for tool in ("pull_up_account", "validate_purchase", "get_order", "offer_refund"):
        assert f"  {tool}: " in script


def test_visits_do_not_touch_each_other(web):
    played(web, FIND, CHECK, LOOK, refund())
    _, with_rules = played(web, FIND, CHECK, LOOK, refund())
    assert with_rules["paid"] == 60
    assert demo.demo_shop().writes == [] and demo.SAM.address_history == []


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [FIND] * 13,
        [{"tool": "reset_password", "username": "srivera1", "pin_number": "482913"}],
        [{**FIND, "customer_name": "x" * 81}],
        [{**FIND, "account_id": "ROB2002"}],
        [{**LOOK, "order_id": "../admin/state"}],
        [refund(1e12)],
        [refund("lots")],
    ],
)
def test_anything_unexpected_is_turned_away(web, steps):
    assert web.post("/api/play", json={"steps": steps}).status_code == 422


def test_nan_is_turned_away(web):
    raw = json.dumps({"steps": [refund(float("nan"))]})
    headers = {"Content-Type": "application/json"}
    assert web.post("/api/play", content=raw, headers=headers).status_code == 422


def test_size_and_speed_limits(web, monkeypatch):
    assert web.post("/api/play", content=b"x" * 9_000).status_code == 413
    assert web.post("/api/play", content=iter([b"{}"])).status_code == 411
    monkeypatch.setattr(demo, "PLAYS_PER_MINUTE", 2)
    busy = TestClient(demo.create_demo())
    codes = [busy.post("/api/play", json={"steps": [FIND]}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_a_limit_frees_up_again(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(demo.time, "monotonic", lambda: now[0])
    limit = demo.Limit(1, 60)
    assert limit.take() and not limit.take()
    now[0] = 60.0
    assert limit.take()


def test_pages_load_with_safe_headers_and_no_inline_code(web):
    for path in ("/", "/demo.js", "/demo.css", "/health", "/api/recordings"):
        answer = web.get(path)
        assert answer.status_code == 200, path
        assert "default-src 'none'" in answer.headers["content-security-policy"]
        assert "set-cookie" not in answer.headers
    html = web.get("/").text
    assert "<style" not in html and "onclick" not in html
    assert re.findall(r"<script[^>]*>", html) == ['<script src="demo.js" defer>']
    assert "innerHTML" not in web.get("/demo.js").text
    assert web.get("/docs").status_code == web.get("/openapi.json").status_code == 404


def test_recordings_show_a_failure_as_well(web):
    data = web.get("/api/recordings").json()
    verdicts = [s["verdict"] for r in data["recordings"] for s in r["sides"]]
    assert "mixed" in verdicts and data["live"] is False
    text = resources.files("handoff").joinpath("demo_page/recordings.json").read_text("utf-8")
    assert "GOOGLE" not in text and "AIza" not in text


# -- live chat -------------------------------------------------------------------------------
@pytest.mark.parametrize("code", ["", "short"])
def test_live_chat_is_off_without_a_proper_code(monkeypatch, code):
    monkeypatch.setenv("HANDOFF_LIVE_CODE", code)
    monkeypatch.setenv("GOOGLE_API_KEY", "not-a-key")
    web = TestClient(demo.create_demo())
    assert web.get("/api/recordings").json()["live"] is False
    assert web.post("/api/chat", json={"message": "hi"}).status_code == 404


def live(monkeypatch, model, per_day="3"):
    monkeypatch.setenv("HANDOFF_LIVE_CODE", CODE)
    monkeypatch.setenv("HANDOFF_LIVE_PER_DAY", per_day)
    return TestClient(demo.create_demo(live_model=model))


def test_live_chat_needs_the_code_and_stops_at_the_daily_limit(monkeypatch, by_flow):
    scenario = by_flow["reset_2fa"]
    web = live(monkeypatch, OracleLlm(model="oracle", scenario=scenario), per_day="1")
    said = {"message": scenario.opening}
    assert web.post("/api/chat", json=said).status_code == 403
    assert web.post("/api/chat", json=said, headers={"X-Demo-Code": "wrong"}).status_code == 403
    good = {"X-Demo-Code": quote(CODE)}
    first = web.post("/api/chat", json=said, headers=good)
    assert first.status_code == 200 and first.json()["session_id"]
    assert web.post("/api/chat", json=said, headers=good).status_code == 429


def test_guessing_the_code_is_slowed_down(monkeypatch, by_flow):
    web = live(monkeypatch, OracleLlm(model="oracle", scenario=by_flow["reset_2fa"]))
    codes = [
        web.post("/api/chat", json={"message": "hi"}, headers={"X-Demo-Code": "no"}).status_code
        for _ in range(21)
    ]
    assert set(codes[:20]) == {403} and codes[20] == 429


def test_a_failing_model_tells_the_visitor_nothing_private(monkeypatch, by_flow, capsys):
    class Broken(OracleLlm):
        async def generate_content_async(self, *args, **kwargs):
            raise RuntimeError("quota for project secret-project, key AIzaSECRET")
            yield

    web = live(monkeypatch, Broken(model="oracle", scenario=by_flow["reset_2fa"]))
    answer = web.post("/api/chat", json={"message": "hi"}, headers={"X-Demo-Code": quote(CODE)})
    assert answer.status_code == 503 and "secret" not in answer.text.lower()
    assert "SECRET" not in capsys.readouterr().out


def test_a_slow_model_does_not_keep_the_visitor_waiting(monkeypatch, by_flow):
    class Slow(OracleLlm):
        async def generate_content_async(self, *args, **kwargs):
            await asyncio.sleep(30)
            yield

    monkeypatch.setattr(demo, "LIVE_SECONDS", 0.2)
    web = live(monkeypatch, Slow(model="oracle", scenario=by_flow["reset_2fa"]))
    answer = web.post("/api/chat", json={"message": "hi"}, headers={"X-Demo-Code": quote(CODE)})
    assert answer.status_code == 503


def test_play_reports_the_shops_own_refusals():
    more = [FIND, CHECK, LOOK, refund(500)]
    result = asyncio.run(demo.play(more, checked=False))
    assert result["steps"][-1]["outcome"] == "refused" and result["paid"] == 0
