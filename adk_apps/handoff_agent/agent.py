"""Handoff as an ADK app, for `adk eval`, `adk web` and `adk deploy`.

With CUSTOMER_API_URL set, the agent calls the customer's real API (with CUSTOMER_API_TOKEN).
Without it, the agent calls the in-process mock, where every eval case starts with
`scenario_id` in session state and a callback turns that into a conversation id routed to the
scenario's own seeded store. The custom metric `system_of_record_success` grades that store.

Environment: HANDOFF_VARIANT (prototype, production_v1, production_v2, production; default
production, the latest release), HANDOFF_MODEL (default gemini-3.5-flash-lite), GOOGLE_API_KEY
for the Gemini API, or GOOGLE_GENAI_USE_VERTEXAI=true on Google Cloud.
"""

import os

import httpx

from handoff.agents import BUILDERS
from handoff.client import CustomerApi
from handoff.evals.adk_eval import TENANTS, start_conversation

if os.environ.get("CUSTOMER_API_URL"):
    _api = CustomerApi(
        base_url=os.environ["CUSTOMER_API_URL"],
        token=os.environ.get("CUSTOMER_API_TOKEN", ""),
    )
else:
    _api = CustomerApi(transport=httpx.ASGITransport(app=TENANTS), backoff_s=0.0)

root_agent = BUILDERS[os.environ.get("HANDOFF_VARIANT", "production")](
    os.environ.get("HANDOFF_MODEL", "gemini-3.5-flash-lite"), _api
)
root_agent.before_agent_callback = start_conversation
