"""The Agent Engine package: the exact AdkApp that would be deployed completes a real flow
locally, and the deployment settings keep secrets out of plain environment variables."""

import asyncio
from pathlib import Path

import pytest

pytest.importorskip("vertexai.agent_engines")

from handoff.agent_engine import REQUIREMENTS, check, deploy_settings
from handoff.evals import scenarios as sc

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("flow", ["refund_initiate", "manage_change_address", "reset_2fa"])
def test_the_packaged_agent_completes_a_flow_end_to_end(flow):
    s = next(x for x in sc.load(ROOT / "data" / "scenarios.jsonl") if x.subflow == flow)
    r = asyncio.run(check(s))
    assert r["success"], r["grade"]


def test_deploy_settings_take_the_token_from_secret_manager_and_cap_instances():
    from google.cloud.aiplatform_v1.types import env_var

    d = deploy_settings(
        "p",
        "europe-west1",
        "https://api.example.com",
        "projects/p/secrets/token",
        "agent@p.iam.gserviceaccount.com",
    )
    token = d["env_vars"]["CUSTOMER_API_TOKEN"]
    assert isinstance(token, env_var.SecretRef) and token.secret == "projects/p/secrets/token"
    assert all(isinstance(v, str) for k, v in d["env_vars"].items() if k != "CUSTOMER_API_TOKEN")
    assert d["env_vars"]["GOOGLE_GENAI_USE_VERTEXAI"] == "true"
    assert d["max_instances"] <= 4 and d["service_account"].endswith("iam.gserviceaccount.com")
    assert any(r.startswith("google-cloud-aiplatform[agent_engines,adk]") for r in REQUIREMENTS)
