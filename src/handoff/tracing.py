"""Per-conversation traces, collected with an ADK plugin.

Every model call and tool call is recorded against the conversation id held in session state.
The same id travels to the customer's API in the X-Conversation-Id header and lands in its
audit log, so one id joins three records: what the model was asked, which tool it chose with
what arguments, and what the system of record did. That join is how a production incident
("the agent refunded twice") is debugged.

A server that never reads these records should not keep them: they hold names and PINs, and would
grow until it runs out of memory. `remember=False` leaves only the conversation id on each span.

The plugin can also pace model calls, which free-tier quotas require on live runs.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from opentelemetry import trace

CONVERSATION = "handoff.conversation_id"  # on exported spans; see telemetry.py


def _short(value: Any, limit: int = 400) -> Any:
    text = str(value)
    return value if len(text) <= limit else text[:limit] + "..."


class Pacer:
    """Spaces calls to at most `per_minute` (0 means no limit)."""

    def __init__(self, per_minute: float = 0) -> None:
        self.interval = 60.0 / per_minute if per_minute else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        if not self.interval:
            return
        async with self._lock:
            now = time.monotonic()
            if now < self._next:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self.interval


class TracePlugin(BasePlugin):
    def __init__(self, pacer: Pacer | None = None, remember: bool = True) -> None:
        super().__init__(name="handoff_trace")
        self.spans: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.remember = remember
        self.pacer = pacer or Pacer()
        self._model_start: dict[str, float] = {}
        self._tool_start: dict[str, float] = {}

    @staticmethod
    def _cid(ctx: Any) -> str:
        return str(ctx.state.get("conversation_id", "unknown"))

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        trace.get_current_span().set_attribute(CONVERSATION, self._cid(callback_context))
        await self.pacer.wait()
        if self.remember:
            self._model_start[self._cid(callback_context)] = time.perf_counter()
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        if not self.remember:
            return None
        cid = self._cid(callback_context)
        started = self._model_start.pop(cid, time.perf_counter())
        usage = llm_response.usage_metadata
        parts = llm_response.content.parts if llm_response.content else []
        self.spans[cid].append(
            {
                "type": "model",
                "agent": callback_context.agent_name,
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "input_tokens": (usage.prompt_token_count or 0) if usage else 0,
                "output_tokens": (usage.candidates_token_count or 0) if usage else 0,
                "calls": [p.function_call.name for p in parts or [] if p.function_call],
                "text": _short(" ".join(p.text for p in parts or [] if p.text)),
            }
        )
        return None

    async def before_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext
    ) -> dict[str, Any] | None:
        trace.get_current_span().set_attribute(CONVERSATION, self._cid(tool_context))
        if self.remember:
            self._tool_start[f"{self._cid(tool_context)}:{tool.name}"] = time.perf_counter()
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.remember:
            return None
        cid = self._cid(tool_context)
        started = self._tool_start.pop(f"{cid}:{tool.name}", time.perf_counter())
        blocked = isinstance(result, dict) and result.get("blocked_by") == "policy"
        self.spans[cid].append(
            {
                "type": "tool",
                "agent": tool_context.agent_name,
                "tool": tool.name,
                "args": tool_args,
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "blocked": blocked,
                "error": bool(isinstance(result, dict) and "error" in result),
                "result": _short(result),
            }
        )
        return None
