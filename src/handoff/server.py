"""HTTP front door for the production agent, as deployed to Cloud Run.

On Cloud Run the model comes from Vertex AI (GOOGLE_GENAI_USE_VERTEXAI=true, with the
service account's identity; no API key), and the customer API is a separate service reached
over HTTPS with a token from Secret Manager. Locally, the same app runs against the Gemini API
and the mock customer API.

Sessions are in memory unless HANDOFF_SESSIONS says otherwise (see `sessions.py`). Memory pins a
conversation to one instance and loses it on a restart; the Terraform sets session affinity for
that reason. With Firestore, any instance can continue any conversation.

When the model doesn't answer in time, or its allowance is used up, the customer gets a 503 with
a sentence they can act on. It names the session, so that sending the message again continues the
conversation instead of starting it over.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from importlib import resources
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from google.adk.errors import StaleSessionError
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService
from google.genai import types
from pydantic import BaseModel, Field

from handoff import models, telemetry
from handoff import sessions as session_stores
from handoff.agents import BUILDERS
from handoff.client import CustomerApi
from handoff.tracing import TracePlugin

APP = "handoff"
log = logging.getLogger("handoff.server")
# Session ids come from the visitor, and Firestore uses them in a document's path.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")
REPLY_SECONDS = 60  # one reply can take several calls to the model
BUSY = "Sorry, I can't answer right now. Please send your message again in a minute."
CLOSED = "Sorry, I can't answer any more messages today. Please try again tomorrow."


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = ""


class ChatOut(BaseModel):
    session_id: str
    reply: str
    tool_calls: list[str]


def create_server(
    model: Any | None = None,
    api: CustomerApi | None = None,
    variant: str = "production",
    sessions: BaseSessionService | None = None,
) -> FastAPI:
    telemetry.start()
    model = models.with_limits(model or os.environ.get("HANDOFF_MODEL", "gemini-3.5-flash"))
    api = api or CustomerApi(
        base_url=os.environ.get("CUSTOMER_API_URL", "http://127.0.0.1:8081"),
        token=os.environ.get("CUSTOMER_API_TOKEN", "agent-token"),
    )
    sessions = sessions or session_stores.from_env()
    tracer = TracePlugin(remember=False)
    runner = Runner(
        app_name=APP,
        agent=BUILDERS[variant](model, api),
        session_service=sessions,
        plugins=[tracer],
    )
    app = FastAPI(title="Handoff support agent")

    page = resources.files("handoff").joinpath("chat.html").read_text("utf-8")

    @app.get("/", response_class=HTMLResponse)
    def chat_page() -> str:
        return page

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/chat")
    async def chat(body: ChatIn) -> ChatOut:
        session_id = body.session_id
        if session_id:
            known = SESSION_ID.fullmatch(session_id) and await sessions.get_session(
                app_name=APP, user_id="web", session_id=session_id
            )
            if not known:
                raise HTTPException(404, "unknown session")
        else:
            session = await sessions.create_session(
                app_name=APP, user_id="web", state={"conversation_id": f"web-{uuid.uuid4().hex}"}
            )
            session_id = session.id
        said: list[str] = []
        calls: list[str] = []
        try:
            async with asyncio.timeout(REPLY_SECONDS):
                async for event in runner.run_async(
                    user_id="web",
                    session_id=session_id,
                    new_message=types.Content(role="user", parts=[types.Part(text=body.message)]),
                ):
                    for part in (event.content.parts if event.content else None) or []:
                        if part.function_call:
                            calls.append(part.function_call.name or "")
                        elif part.text and not part.thought and not event.partial:
                            said.append(part.text)
        except StaleSessionError:
            # Another instance is answering this conversation. Writes already made are safe to
            # repeat: their idempotency keys come from the conversation, not from the instance.
            raise HTTPException(409, "still answering the last message") from None
        except Exception as error:
            if not models.is_outage(error):
                raise
            # The provider's own words can name the project, so only the kind of error is kept.
            daily = models.is_daily_limit(error)
            log.warning(
                "no answer from the model: %s %s%s",
                type(error).__name__,
                getattr(error, "code", ""),
                " (daily limit)" if daily else "",
            )
            headers = {"X-Session-Id": session_id} | ({} if daily else {"Retry-After": "60"})
            raise HTTPException(503, CLOSED if daily else BUSY, headers=headers) from None
        return ChatOut(session_id=session_id, reply=" ".join(said).strip(), tool_calls=calls)

    app.state.chat = chat  # the public demo calls it behind its own checks

    return app
