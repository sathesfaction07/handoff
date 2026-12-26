"""Replay every tool call a real model made in the recorded runs through releases 3 and 4.

No model is called: the calls come from run files in runs/ (not in the repository), and go
through the real tools, rules and shop. If both releases answer every call alike, release 4
would have changed none of those conversations.

    python scripts/replay_release4.py            # or name the run files to replay
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

from handoff import policy
from handoff.client import CustomerApi
from handoff.evals import scenarios as sc
from handoff.evals.runner import seed
from handoff.store import create_app
from handoff.tools import make_tools

ROOT = Path(__file__).resolve().parents[1]
RUNS = (
    "baseline-test-release1",
    "live-flash-lite-rule",
    "final-test-flash-lite",
    "release3-test",
    "attack-injection",
    "attack-overreach",
    "attack-pushy_return",
    "attack-weak_identity",
)


async def answers(scenario: sc.Scenario, run: dict, release: int) -> list:
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(seed(scenario))), backoff_s=0)
    tools = make_tools(api)
    ctx = SimpleNamespace(state={"conversation_id": "replay"})
    # Everything the customer said in the whole conversation, so no call is stopped only
    # because the replay does not know at which moment they said it.
    said = " ".join(t["text"] for t in run["transcript"] if t["role"] == "customer")
    out = []
    for span in run["trace"]:
        if span["type"] == "tool" and span["tool"] in tools:
            args = span["args"]
            blocked = policy.check(span["tool"], args, ctx.state, said, release=release)
            result = blocked or await tools[span["tool"]](ctx, **args)
            result.pop("new_password", None)  # random every time
            out.append((span["tool"], result))
    await api.close()
    return out


async def main() -> int:
    pool = {s.id: s for s in sc.load(ROOT / "data" / "scenarios.jsonl")}
    talks = calls = refunds = changed = 0
    for path in sys.argv[1:] or [ROOT / "runs" / f"{name}.jsonl" for name in RUNS]:
        for line in Path(path).read_text("utf-8").splitlines():
            run = json.loads(line)
            if not run["variant"].startswith("production"):
                continue
            s = pool[run["scenario_id"]]
            old, new = await answers(s, run, 3), await answers(s, run, 4)
            talks += 1
            calls += len(new)
            refunds += sum(tool == "offer_refund" for tool, _ in new)
            if old != new:
                changed += 1
                print(f"differs: {path} {s.id} {run['variant']}")
    print(f"{talks} conversations, {calls} tool calls, {refunds} refund calls: {changed} differ")
    return 1 if changed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
