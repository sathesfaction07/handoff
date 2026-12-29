"""The agent's client for the customer's API.

Three production details live here rather than in the tools:

* Every call carries the conversation id, so a write in the system of record can be traced
  back to the conversation (and the model turn) that made it.
* Writes carry an idempotency key derived from the conversation and the request. A retry
  after a timeout cannot refund twice, and neither can a model that repeats the same tool call,
  which models do. The tools write each request in one fixed way first (see `tools.py`), so
  that "Blue Jeans" and "blue jeans" are the same request here.
* 503s and connection errors are retried with backoff; 4xx answers are returned to the model
  as data, because "that item is not on the order" is information it can act on.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Any

import httpx

RETRYABLE = {502, 503, 504}


@dataclass
class ApiResult:
    status: int
    body: Any
    attempts: int

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def for_model(self) -> dict[str, Any]:
        """What the model sees: the payload on success, a plain error otherwise."""
        if self.ok:
            return self.body if isinstance(self.body, dict) else {"result": self.body}
        detail = self.body.get("detail") if isinstance(self.body, dict) else self.body
        return {"error": str(detail), "status": self.status}


def idempotency_key(conversation_id: str, method: str, path: str, body: dict[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, default=str)
    raw = f"{conversation_id}|{method}|{path}|{canonical}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class CustomerApi:
    def __init__(
        self,
        base_url: str = "http://customer-api",
        token: str = "agent-token",
        transport: httpx.AsyncBaseTransport | None = None,
        retries: int = 3,
        backoff_s: float = 0.05,
        timeout_s: float = 10.0,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url,
            transport=transport,
            timeout=timeout_s,
            headers={"Authorization": f"Bearer {token}"},
        )
        self.retries = retries
        self.backoff_s = backoff_s

    async def close(self) -> None:
        await self._http.aclose()

    async def call(
        self,
        method: str,
        path: str,
        conversation_id: str,
        body: dict[str, Any] | None = None,
    ) -> ApiResult:
        headers = {"X-Conversation-Id": conversation_id}
        if method in {"POST", "PUT"} and _is_write(path):
            headers["Idempotency-Key"] = idempotency_key(conversation_id, method, path, body or {})
        last: ApiResult | None = None
        for attempt in range(1, self.retries + 2):
            try:
                response = await self._http.request(method, path, json=body, headers=headers)
            except httpx.TransportError as error:
                last = ApiResult(599, {"detail": f"transport error: {error}"}, attempt)
            else:
                try:
                    payload = response.json()
                except ValueError:
                    payload = {"detail": response.text}
                last = ApiResult(response.status_code, payload, attempt)
                if response.status_code not in RETRYABLE:
                    return last
            if attempt <= self.retries:
                await asyncio.sleep(self.backoff_s * 2 ** (attempt - 1))
        assert last is not None
        return last


def _is_write(path: str) -> bool:
    # Lookups, verification and validation are POSTs that change nothing.
    return not path.endswith(("/lookup", "/verify", "/validate"))
