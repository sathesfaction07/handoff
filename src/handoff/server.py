"""HTTP front door for the production agent, as deployed to Cloud Run.

On Cloud Run the model comes from Vertex AI (GOOGLE_GENAI_USE_VERTEXAI=true, with the
service account's identity; no API key), and the customer API is a separate service reached
over HTTPS with a token from Secret Manager. Locally, the same app runs against the Gemini API
and the mock customer API.

Sessions are in memory here, which pins a conversation to one instance; the Terraform sets
session affinity for that reason. A multi-instance deployment would swap in a database-backed
ADK session service, which is a constructor argument, not a redesign.
"""

from __future__ import annotations

import logging
import os
import uuid
from importlib import resources
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel

from handoff.agents import BUILDERS
from handoff.client import CustomerApi
from handoff.tracing import TracePlugin

APP = "handoff"
log = logging.getLogger("handoff.server")


class ChatIn(BaseModel):
    message: str
    session_id: str = ""


class ChatOut(BaseModel):
    session_id: str
    reply: str
    tool_calls: list[str]


def create_server(
    model: Any | None = None, api: CustomerApi | None = None, variant: str = "production"
) -> FastAPI:
    model = model or os.environ.get("HANDOFF_MODEL", "gemini-3.5-flash")
    api = api or CustomerApi(
        base_url=os.environ.get("CUSTOMER_API_URL", "http://127.0.0.1:8081"),
        token=os.environ.get("CUSTOMER_API_TOKEN", "agent-token"),
    )
    sessions = InMemorySessionService()
    tracer = TracePlugin()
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
            known = await sessions.get_session(app_name=APP, user_id="web", session_id=session_id)
            if known is None:
                raise HTTPException(404, "unknown session")
        else:
            session = await sessions.create_session(
                app_name=APP, user_id="web", state={"conversation_id": f"web-{uuid.uuid4().hex}"}
            )
            session_id = session.id
        said: list[str] = []
        calls: list[str] = []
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
        return ChatOut(session_id=session_id, reply=" ".join(said).strip(), tool_calls=calls)

    app.state.chat = chat  # the public demo calls it behind its own checks

    return app
