"""How long to wait for the model, and how to tell an outage from a mistake of ours.

Gemini sometimes accepts a request and never answers it, and the client library waits for ever
unless told otherwise. So each call to the model has a time limit and is tried again, and
`server.py` limits the whole reply as well. Trying again is safe: a call to the model only asks
what to do next. Nothing has been done yet when it fails.

The library can retry too, but which failures it retries depends on its version and on whether
aiohttp is installed: google-genai 2.34 with aiohttp doesn't retry a timeout. So it is done here.
"""

from __future__ import annotations

import asyncio
import importlib
import random
from collections.abc import AsyncGenerator
from typing import Any, ClassVar

from google.adk.models import LLMRegistry
from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import errors, types

CALL_SECONDS = 15.0  # Google refuses a limit under 10
ATTEMPTS = 3
PATIENT_SECONDS, PATIENT_ATTEMPTS, PATIENT_PAUSE = 60.0, 6, 8.0
OUTAGE_CODES = frozenset({408, 429, 500, 502, 503, 504, 529})


def _network_errors() -> tuple[type[Exception], ...]:
    """The Gemini client uses whichever of these is installed, and each has its own errors."""
    found = []
    for module, name in (
        ("httpx", "TransportError"),
        ("httpx2", "TransportError"),
        ("aiohttp", "ClientConnectionError"),
        ("google.auth.exceptions", "TransportError"),
    ):
        try:
            found.append(getattr(importlib.import_module(module), name))
        except ImportError:
            continue
    return tuple(found)


OUTAGES = (TimeoutError, *_network_errors())


class _TriesAgain:
    """Goes in front of a model class. An outage is tried again unless part of the answer has
    already been passed on."""

    _patient: ClassVar[bool] = False

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        attempts, pause = (PATIENT_ATTEMPTS, PATIENT_PAUSE) if self._patient else (ATTEMPTS, 1.0)
        for attempt in range(1, attempts + 1):
            # The model class edits the request it is given, so each try starts from the original.
            request = llm_request.model_copy(
                update={
                    "contents": list(llm_request.contents),
                    "config": llm_request.config.model_copy(),
                }
            )
            answered = False
            try:
                async for response in super().generate_content_async(request, stream):  # type: ignore[misc]
                    answered = True
                    yield response
                return
            except Exception as error:
                if answered or attempt == attempts or not is_outage(error):
                    raise
                if self._patient and is_daily_limit(error):
                    raise
            await asyncio.sleep(attempt * pause * random.uniform(0.5, 1.0))


def with_limits(model: Any, patient: bool = False) -> Any:
    """A model given by name, with the time limit and retries. Anything else is left alone.

    `patient` is for evaluations. Nobody is waiting for the reply, and giving up throws away a
    conversation that has already used some of the day's free allowance."""
    if not isinstance(model, str):
        return model
    kind = LLMRegistry.resolve(model)
    if not issubclass(kind, Gemini):
        return model

    class Limited(_TriesAgain, kind):  # type: ignore[misc, valid-type]
        # Without ClassVar, pydantic would take this for a private field and leave the default.
        _patient: ClassVar[bool] = patient

    seconds = PATIENT_SECONDS if patient else CALL_SECONDS
    return Limited(
        model=model,
        client_kwargs={"http_options": types.HttpOptions(timeout=int(seconds * 1000))},
    )


def is_outage(error: Exception) -> bool:
    """Whether waiting could help. A wrong key or model name never gets better by waiting."""
    if isinstance(error, errors.APIError):
        return error.code in OUTAGE_CODES
    return isinstance(error, OUTAGES)


def is_daily_limit(error: Exception) -> bool:
    """Gemini's free allowance for the day is used up, so a minute's wait won't help."""
    return isinstance(error, errors.APIError) and error.code == 429 and "PerDay" in str(error)
