"""Package the production agent for Vertex AI Agent Engine, check it, and (optionally) deploy.

    python scripts/deploy_agent_engine.py                  # local check only: no cloud calls
    python scripts/deploy_agent_engine.py --deploy --project P --region europe-west1 \
        --staging-bucket gs://B --customer-api-url https://... \
        --token-secret projects/P/secrets/customer-api-token --service-account SA

The check runs one conversation per support flow through the exact AdkApp that would be
deployed, with the oracle model, and refuses to deploy unless every flow succeeds. Deploying
creates billable resources in your project; this repository never does it.
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from handoff.agent_engine import check, deploy_settings, make_app, production_agent  # noqa: E402
from handoff.evals import scenarios as sc  # noqa: E402


def one_per_flow() -> list[sc.Scenario]:
    seen: dict[str, sc.Scenario] = {}
    for s in sc.load(ROOT / "data" / "scenarios.jsonl"):
        if s.split == "test":
            seen.setdefault(s.subflow, s)
    return list(seen.values())


async def run_checks() -> bool:
    ok = True
    for s in one_per_flow():
        r = await check(s)
        ok &= r["success"]
        print(f"{'ok  ' if r['success'] else 'FAIL'} {s.subflow:<24} {r['turns']} turns")
    return ok


def main() -> int:
    logging.getLogger("google_adk").setLevel(logging.ERROR)
    p = argparse.ArgumentParser()
    p.add_argument("--deploy", action="store_true")
    for name in (
        "project",
        "region",
        "staging-bucket",
        "customer-api-url",
        "token-secret",
        "service-account",
    ):
        p.add_argument(f"--{name}", default="")
    args = p.parse_args()
    if not asyncio.run(run_checks()):
        print("not deploying: the packaged agent failed a flow")
        return 1
    if not args.deploy:
        print("checked; add --deploy and the project settings to deploy")
        return 0
    missing = [k for k, v in vars(args).items() if k != "deploy" and not v]
    if missing:
        return f"missing: {', '.join(missing)}"
    import google.auth
    import vertexai
    from google.adk.models.google_llm import Gemini
    from vertexai import agent_engines

    from handoff.client import CustomerApi

    # The check above configured anonymous credentials; deploying uses the real ones.
    credentials, _ = google.auth.default()
    vertexai.init(
        project=args.project,
        location=args.region,
        staging_bucket=args.staging_bucket,
        credentials=credentials,
    )
    agent = production_agent(
        Gemini(model="gemini-3.5-flash-lite"), CustomerApi(base_url=args.customer_api_url)
    )
    remote = agent_engines.create(
        make_app(agent),
        **deploy_settings(
            args.project,
            args.region,
            args.customer_api_url,
            args.token_secret,
            args.service_account,
        ),
    )
    print("deployed:", remote.resource_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
