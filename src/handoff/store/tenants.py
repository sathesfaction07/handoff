"""One API process serving many isolated conversations.

`adk eval` builds the agent once and runs every eval case through it, so the customer API
cannot be seeded per case at construction time the way the in-house runner does. Instead,
each conversation id carries its scenario id (`<scenario_id>~<nonce>`), and this ASGI app
lazily creates and seeds a separate store for each conversation. The latest store per
scenario stays reachable, so a metric can grade the system of record afterwards.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from handoff.store.api import Faults, create_app
from handoff.store.state import Store

SEP = "~"


class TenantRouter:
    def __init__(self, seeder: Callable[[str], Store | None]) -> None:
        self._seeder = seeder
        self._apps: dict[str, Any] = {}
        self._stores: dict[str, Store] = {}
        self.latest: dict[str, Store] = {}

    def store_for(self, conversation_id: str) -> Store | None:
        if conversation_id not in self._stores:
            scenario_id = conversation_id.split(SEP, 1)[0]
            store = self._seeder(scenario_id)
            if store is None:
                return None
            self._stores[conversation_id] = store
            self._apps[conversation_id] = create_app(store, faults=Faults())
            self.latest[scenario_id] = store
        return self._stores[conversation_id]

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        conversation_id = headers.get("x-conversation-id", "")
        if self.store_for(conversation_id) is None:
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b'{"detail": "no scenario for this conversation id"}',
                }
            )
            return
        await self._apps[conversation_id](scope, receive, send)
