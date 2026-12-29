"""Vertex AI Agent Engine: the production agent on Google's managed ADK runtime.

The alternative to the Cloud Run service in `infra/`: Agent Engine runs the ADK agent, keeps
its sessions in a managed session service (so conversations survive scaling and restarts,
which the Cloud Run version needs a database for), and traces to Cloud Trace.

What is deployed is exactly what `make_app` builds, and `check` runs that same object
locally, end to end, before anything is deployed: a full conversation through
`AdkApp.async_stream_query`, against the mock API, graded from the store. With the oracle
model it needs no key and costs nothing, so CI runs it.

Deployment itself (`scripts/deploy_agent_engine.py --deploy`) needs a Google Cloud project
with billing, and is not run by this repository.
"""

from __future__ import annotations

from typing import Any

import httpx

from handoff.agents import BUILDERS
from handoff.client import CustomerApi
from handoff.evals import scenarios as sc
from handoff.evals.adk_eval import APP_NAME, TENANTS, start_conversation
from handoff.evals.customers import RuleCustomer
from handoff.evals.grade import grade
from handoff.tracing import TracePlugin

# What the managed runtime installs: the same ADK as the package, plus the runtime's SDK.
REQUIREMENTS = [
    "google-adk>=2.15",
    "google-cloud-aiplatform[agent_engines,adk]>=1.110",
    "httpx>=0.27",
    "fastapi>=0.110",
    "pydantic>=2",
]


LOCAL_PROJECT = "handoff-local-check"  # a placeholder: the local check calls no Google API


def make_app(agent: Any, local: bool = False) -> Any:
    """The AdkApp Agent Engine runs. With `local`, it is configured with a placeholder project
    and anonymous credentials, so the check can never reach, or bill, a real project, whatever
    credentials the machine running it happens to have."""
    import vertexai
    from vertexai import agent_engines

    if local:
        from google.auth.credentials import AnonymousCredentials

        vertexai.init(
            project=LOCAL_PROJECT, location="europe-west1", credentials=AnonymousCredentials()
        )
    return agent_engines.AdkApp(
        agent=agent, app_name=APP_NAME, plugins=[TracePlugin(remember=False)]
    )


def production_agent(model: Any, api: CustomerApi) -> Any:
    agent = BUILDERS["production"](model, api)
    agent.before_agent_callback = start_conversation
    return agent


def deploy_settings(
    project: str,
    region: str,
    customer_api_url: str,
    token_secret: str,
    service_account: str,
    model: str = "gemini-3.5-flash-lite",
) -> dict[str, Any]:
    """Arguments for `agent_engines.create`: the model from Vertex AI under the agent's own
    service account, the customer-API token from Secret Manager (never in the environment as
    plain text), and instances capped, which also caps model spend under load."""
    from google.cloud.aiplatform_v1.types import env_var

    return {
        "display_name": "handoff-production",
        "description": "Retail support agent: router, four specialists, policy in code.",
        "requirements": REQUIREMENTS,
        "extra_packages": ["src/handoff"],
        "env_vars": {
            "HANDOFF_VARIANT": "production",
            "HANDOFF_MODEL": model,
            "GOOGLE_GENAI_USE_VERTEXAI": "true",
            "GOOGLE_CLOUD_LOCATION": region,
            "CUSTOMER_API_URL": customer_api_url,
            "HANDOFF_TODAY": "real",  # the calendar; the tests use a fixed day in 2020
            "CUSTOMER_API_TOKEN": env_var.SecretRef(secret=token_secret, version="latest"),
        },
        "service_account": service_account,
        "min_instances": 1,
        "max_instances": 4,
        "container_concurrency": 8,
        "resource_limits": {"cpu": "2", "memory": "2Gi"},
    }


def _texts(event: Any) -> list[str]:
    content = event.get("content") if isinstance(event, dict) else getattr(event, "content", None)
    if not content:
        return []
    parts = content.get("parts") if isinstance(content, dict) else content.parts
    out = []
    for p in parts or []:
        text = p.get("text") if isinstance(p, dict) else getattr(p, "text", None)
        if text:
            out.append(text)
    return out


async def check(scenario: sc.Scenario, model: Any = None, max_turns: int = 16) -> dict[str, Any]:
    """One full conversation through the AdkApp that would be deployed; graded from the
    store. Uses the oracle model unless another is given."""
    if model is None:
        from handoff.evals.oracle import OracleLlm

        model = OracleLlm(model="oracle", scenario=scenario)
    api = CustomerApi(transport=httpx.ASGITransport(app=TENANTS), backoff_s=0.0)
    app = make_app(production_agent(model, api), local=True)
    session = await app.async_create_session(user_id="customer", state={"scenario_id": scenario.id})
    session_id = session["id"] if isinstance(session, dict) else session.id
    customer = RuleCustomer(scenario)
    message, turns = customer.opening(), 0
    try:
        for turns in range(1, max_turns + 1):  # noqa: B007 - reported after the loop
            said = []
            async for event in app.async_stream_query(
                user_id="customer", session_id=session_id, message=message
            ):
                said += _texts(event)
            message, done = await customer.reply(" ".join(said))
            if done:
                break
    finally:
        await api.close()
    store = TENANTS.latest[scenario.id]
    snap = store.snapshot()
    g = grade(scenario, snap["writes"], snap["events"])
    return {"scenario": scenario.id, "turns": turns, "success": g.success, "grade": g}
