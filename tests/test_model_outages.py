"""What the customer gets when the model stalls, refuses or recovers.

The real Gemini client talks to a stand-in for Google on this computer, so the time limit, the
retries and the errors are the library's own. No key, no allowance used."""

import asyncio
import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient

from handoff import models, server
from handoff.cli import main
from handoff.client import CustomerApi
from handoff.evals.customers import RuleCustomer
from handoff.evals.oracle import OracleLlm, plan
from handoff.evals.runner import seed
from handoff.store import create_app

PRIVATE = "project-1234567"


def refusal(code, status, quota=""):
    violation = {"quotaId": quota, "quotaDimensions": {"project": PRIVATE}}
    error = {"code": code, "status": status, "message": f"Refused for {PRIVATE}. {quota}"}
    return code, {"error": error | {"details": [{"violations": [violation]}]}}


DAILY = refusal(429, "RESOURCE_EXHAUSTED", "GenerateRequestsPerDayPerProjectPerModel-FreeTier")
MINUTE = refusal(429, "RESOURCE_EXHAUSTED", "GenerateRequestsPerMinutePerProjectPerModel-FreeTier")
OVERLOADED = refusal(503, "UNAVAILABLE")
BAD_KEY = refusal(400, "INVALID_ARGUMENT")
HELLO = (
    200,
    {
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": "Hello!"}]}, "finishReason": "STOP"}
        ]
    },
)
STALL, HANG_UP = "stall", "hang up"


class Google:
    """Plays `script` one request at a time, then repeats its last line."""

    def __init__(self):
        self.script, self.requests, self.over = [HELLO], 0, threading.Event()
        google = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                line = google.script[min(google.requests, len(google.script) - 1)]
                google.requests += 1
                if line in (STALL, HANG_UP):  # accepted, and never answered
                    if line == STALL:
                        google.over.wait(20)
                    self.close_connection = True
                    return
                code, body = line
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def says(self, *script):
        self.script, self.requests = list(script), 0

    def close(self):
        self.over.set()
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def google(monkeypatch):
    fake = Google()
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", fake.url)
    monkeypatch.setenv("GOOGLE_API_KEY", "not-a-key")
    for name in ("GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "HANDOFF_SESSIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HANDOFF_MODEL", "gemini-3.5-flash")
    monkeypatch.setattr(models, "CALL_SECONDS", 1.0)
    yield fake
    fake.close()


@pytest.fixture
def web(google, by_flow):
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(seed(by_flow["reset_2fa"]))))
    with TestClient(server.create_server(api=api), raise_server_exceptions=False) as client:
        yield client


@pytest.mark.parametrize(
    "trouble", [STALL, HANG_UP, OVERLOADED, MINUTE], ids=["stall", "hang up", "503", "429"]
)
def test_one_bad_moment_is_tried_again_and_the_customer_never_knows(google, web, trouble):
    google.says(trouble, HELLO)
    answer = web.post("/chat", json={"message": "hi"})
    assert answer.status_code == 200 and answer.json()["reply"] == "Hello!"
    assert google.requests == 2


def test_a_model_that_never_answers_does_not_keep_the_customer_waiting(google, web, caplog):
    google.says(STALL)
    started = time.monotonic()
    answer = web.post("/chat", json={"message": "hi"})
    assert time.monotonic() - started < 10
    assert google.requests == models.ATTEMPTS
    assert answer.status_code == 503 and answer.json() == {"detail": server.BUSY}
    assert answer.headers["Retry-After"] == "60"
    assert "no answer from the model" in caplog.text

    # The same conversation carries on once the model is back.
    google.says(HELLO)
    session_id = answer.headers["X-Session-Id"]
    again = web.post("/chat", json={"message": "hi", "session_id": session_id})
    assert again.status_code == 200 and again.json()["session_id"] == session_id


def test_a_used_up_day_says_so_and_names_nothing_private(google, web, caplog):
    google.says(DAILY)
    answer = web.post("/chat", json={"message": "hi"})
    assert answer.status_code == 503 and answer.json() == {"detail": server.CLOSED}
    assert "Retry-After" not in answer.headers  # a minute's wait won't help
    ours = [r.getMessage() for r in caplog.records if r.name == "handoff.server"]
    assert len(ours) == 1 and "429 (daily limit)" in ours[0] and PRIVATE not in ours[0]


def test_a_wrong_key_is_not_passed_off_as_a_busy_moment(google, web):
    google.says(BAD_KEY)
    answer = web.post("/chat", json={"message": "hi"})
    assert answer.status_code == 500 and google.requests == 1
    assert PRIVATE not in answer.text


def test_the_whole_reply_has_a_limit_too(google, web, monkeypatch):
    monkeypatch.setattr(server, "REPLY_SECONDS", 0.2)  # less than one call may take
    google.says(STALL)
    answer = web.post("/chat", json={"message": "hi"})
    assert answer.status_code == 503 and google.requests <= 1


@pytest.mark.parametrize("resent_in", ["the same conversation", "a new conversation"])
def test_resending_after_an_outage_does_not_refund_twice(by_flow, resent_in):
    """The refund is made, then the model goes quiet before the customer hears about it."""
    s = copy.deepcopy(by_flow["refund_initiate"])
    # With one item, the shop's own limit (the order's total) would stop the second refund.
    s.order["items"].append({"name": "winter jacket", "amount": 500.0})
    store = seed(s)

    class QuietAfterRefund(OracleLlm):
        async def generate_content_async(self, llm_request, stream=False):
            if store.writes and not went_quiet:
                went_quiet.append(True)
                raise httpx.ReadTimeout("no answer")
            if len(llm_request.contents) == 1:  # a new conversation: a model starts from nothing
                self.steps = plan(self.scenario, self.fault)
                self.transferred = self.said_wrap_up = False
            async for response in super().generate_content_async(llm_request, stream):
                yield response

    went_quiet = []
    model = QuietAfterRefund(model="oracle", scenario=s, fault="duplicate_refund")
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)), backoff_s=0.0)
    customer, message, session_id, codes = RuleCustomer(s), s.opening, "", []
    with TestClient(server.create_server(model, api)) as web:
        for _ in range(16):
            answer = web.post("/chat", json={"message": message, "session_id": session_id})
            codes.append(answer.status_code)
            if answer.status_code == 503:
                new = resent_in == "a new conversation"
                session_id = "" if new else answer.headers["X-Session-Id"]
                continue  # the customer sends the same message again
            session_id = answer.json()["session_id"]
            message, done = asyncio.run(customer.reply(answer.json()["reply"]))
            if done:
                break
    assert codes.count(503) == 1 and codes[-1] == 200
    assert [w.kind for w in store.writes] == ["refund"]


@pytest.mark.parametrize(
    ("module", "error"),
    [
        ("httpx", "ReadTimeout"),
        ("httpx", "RemoteProtocolError"),
        ("httpx2", "ReadTimeout"),
        ("aiohttp", "ServerDisconnectedError"),
        ("google.auth.exceptions", "TransportError"),
    ],
)
def test_every_network_librarys_errors_count_as_an_outage(module, error):
    """Which one the Gemini client uses depends on what is installed."""
    library = pytest.importorskip(module)
    assert models.is_outage(getattr(library, error)("gone"))
    assert not models.is_outage(ValueError("a mistake of ours"))


def test_only_a_gemini_model_given_by_name_gets_the_limits(by_flow):
    ready = OracleLlm(model="oracle", scenario=by_flow["reset_2fa"])
    assert models.with_limits(ready) is ready
    made = models.with_limits("gemini-3.5-flash")
    assert made.model == "gemini-3.5-flash"
    assert made.client_kwargs["http_options"].timeout == 15_000


def test_the_chat_page_keeps_the_conversation_after_an_outage(web):
    page = web.get("/").text
    assert 'r.headers.get("X-Session-Id")' in page and "input.value = text" in page


@pytest.mark.parametrize("trouble", [STALL, OVERLOADED, DAILY], ids=["stall", "503", "daily limit"])
def test_an_outage_stops_an_evaluation_and_is_not_scored(google, monkeypatch, tmp_path, trouble):
    """The agent did nothing wrong, so the conversation is run again later, not marked failed."""
    # Short only when nothing ever answers. A slow computer needs time to get through.
    monkeypatch.setattr(models, "PATIENT_SECONDS", 1.0 if trouble == STALL else 15.0)
    monkeypatch.setattr(models, "PATIENT_PAUSE", 0.01)
    google.says(trouble)
    out = tmp_path / "run.jsonl"
    command = ["eval", "--variant", "production", "--limit", "1", "--out", str(out), "--resume"]
    assert main([*command, "--model", "gemini-3.5-flash"]) == 3
    assert out.read_text() == ""
    assert google.requests == (1 if trouble == DAILY else models.PATIENT_ATTEMPTS)
