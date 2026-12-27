"""Where conversations are kept, chosen by HANDOFF_SESSIONS.

| Value | Conversations are kept | Survive a restart |
|:--|:--|:--|
| `memory` (default) | In this process | No |
| `sqlite:<path>` | In a local file. For one machine, and for the tests | Yes |
| `firestore` | In Cloud Firestore, shared by every instance | Yes |

What survives matters beyond the chat text. The conversation id is part of every idempotency
key, and the facts the policy checks (who was verified, what was refunded) live in the session.
Lose the session and both protections start again from nothing.
"""

from __future__ import annotations

import os

from google.adk.sessions import BaseSessionService, InMemorySessionService


def from_env() -> BaseSessionService:
    """The configured session service. A value it doesn't know stops the start-up: falling back
    to memory would look fine until the first restart lost every conversation."""
    where = os.environ.get("HANDOFF_SESSIONS", "").strip() or "memory"
    if where == "memory":
        return InMemorySessionService()
    if where.startswith("sqlite:") and (path := where.removeprefix("sqlite:")):
        from google.adk.sessions.sqlite_session_service import SqliteSessionService

        return SqliteSessionService(path)
    if where == "firestore":  # needs the `hosted` extra
        from google.adk.integrations.firestore.firestore_session_service import (
            FirestoreSessionService,
        )

        return FirestoreSessionService()
    raise ValueError(f"HANDOFF_SESSIONS must be memory, sqlite:<path> or firestore, not {where!r}")
