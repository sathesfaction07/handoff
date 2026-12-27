"""Send traces to any OpenTelemetry service, without what customers said.

ADK already makes a span for every agent, model and tool call. This turns the export on when the
standard OTEL_EXPORTER_OTLP_ENDPOINT (or _TRACES_ENDPOINT) variable is set, and does nothing
otherwise. `TracePlugin` adds the conversation id to each span, so a trace can be matched with
the customer API's audit log.

Prompts, replies and tool arguments hold names, email addresses and PINs here, and the traces go
to another company, so they are kept out. ADK has two settings for that. Its current trace format
leaves content out unless asked; its older one, still selectable, puts it in unless told not to.
Both are set to leave it out, unless the environment already says otherwise.
"""

from __future__ import annotations

import os

NO_CONTENT = {
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "NO_CONTENT",  # current format
    "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS": "false",  # older format
}
ENDPOINTS = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
_started = False


def start() -> bool:
    """Turn on trace export if an endpoint is configured. Says whether it is on."""
    global _started
    if not any(os.environ.get(name) for name in ENDPOINTS):
        return False
    for name, value in NO_CONTENT.items():
        os.environ.setdefault(name, value)
    os.environ.setdefault("OTEL_SERVICE_NAME", "handoff")
    if not _started:  # OpenTelemetry accepts one provider per process
        from google.adk.telemetry.setup import maybe_set_otel_providers

        maybe_set_otel_providers()
        _started = True
    return True
