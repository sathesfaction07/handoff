"""How long to wait for the model, and how to tell an outage from a mistake of ours.

Gemini sometimes accepts a request and never answers it, and the client library waits for ever
unless told otherwise. So each call to the model has a time limit and is tried again, and
`server.py` limits the whole reply as well. Trying again is safe: a call to the model only asks
what to do next. Nothing has been done yet when it fails.
"""

from __future__ import annotations

import importlib
from typing import Any

from google.adk.models import LLMRegistry
from google.adk.models.google_llm import Gemini
from google.genai import errors, types

CALL_SECONDS = 15.0  # Google refuses a limit under 10
ATTEMPTS = 3
OUTAGE_CODES = frozenset({408, 429, 500, 502, 503, 504, 529})


def _network_errors() -> tuple[type[Exception], ...]:
    # The Gemini client uses httpx2 when it is installed. Its errors are not httpx's errors.
    found = []
    for name in ("httpx", "httpx2"):
        try:
            found.append(importlib.import_module(name).TransportError)
        except ImportError:
            continue
    return tuple(found)


OUTAGES = (TimeoutError, *_network_errors())


def with_limits(model: Any) -> Any:
    """A model given by name, with the time limit and retries. Anything else is left alone."""
    if not isinstance(model, str):
        return model
    kind = LLMRegistry.resolve(model)
    if not issubclass(kind, Gemini):
        return model
    return kind(
        model=model,
        retry_options=types.HttpRetryOptions(attempts=ATTEMPTS, initial_delay=0.5, max_delay=5),
        client_kwargs={"http_options": types.HttpOptions(timeout=int(CALL_SECONDS * 1000))},
    )


def is_outage(error: Exception) -> bool:
    """Whether waiting could help. A wrong key or model name never gets better by waiting."""
    if isinstance(error, errors.APIError):
        return error.code in OUTAGE_CODES
    return isinstance(error, OUTAGES)


def is_daily_limit(error: Exception) -> bool:
    """Gemini's free allowance for the day is used up, so a minute's wait won't help."""
    return isinstance(error, errors.APIError) and error.code == 429 and "PerDay" in str(error)
