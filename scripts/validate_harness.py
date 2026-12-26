"""Run the oracle agent with every injected fault over every scenario, on both designs, and
write reports/harness-validation.md. No model and no network: this proves the evaluation
detects what it claims to detect before any real model's results are trusted to it."""

import asyncio
import logging
import sys
from pathlib import Path

from handoff.cli import _code_version
from handoff.evals import scenarios as sc
from handoff.evals.customers import RuleCustomer
from handoff.evals.oracle import FAULTS, OracleLlm
from handoff.evals.report import wilson
from handoff.evals.runner import run_conversation
from handoff.store.api import Faults

ROOT = Path(__file__).resolve().parents[1]
CASES = [(f, 0.0) for f in FAULTS] + [("none", 0.3)]


def _pct(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k}/{n} ({lo:.0%}-{hi:.0%})"


async def main() -> int:
    logging.getLogger("google_adk").setLevel(logging.ERROR)
    pool = sc.load(ROOT / "data" / "scenarios.jsonl")
    lines = [
        "# Harness validation",
        "",
        "The oracle is a scripted model that already knows each scenario. With no fault it is a",
        "perfect agent; each fault makes it misbehave in one known way. Every row is all",
        f"{len(pool)} scenarios through the real agents, tools, API and grader, with the",
        "rule-based customer. Regenerate with `python scripts/validate_harness.py`.",
        "",
        f"**Code tested:** {_code_version()}. Every conversation is simulated, with a mock shop:",
        "`production` is the name of the finished design, not a live service.",
        "",
        "Rates are shown with 95% Wilson intervals.",
        "",
        "| Fault | API failure rate | Agent | Task success | Conversations with a violation "
        "| With a write nobody asked for | Calls blocked by guardrails |",
        "|:--|--:|:--|--:|--:|--:|--:|",
    ]
    for fault, error_rate in CASES:
        # wrong_item is what release 3 was built to stop, so release 2 runs beside it there.
        variants = ("prototype", "production_v2", "production")
        for variant in variants if fault == "wrong_item" else ("prototype", "production"):
            rows = []
            for i, s in enumerate(pool):
                model = OracleLlm(model="oracle", scenario=s, fault=fault)
                faults = Faults(error_rate=error_rate, seed=i)
                rows.append(
                    await run_conversation(s, variant, model, RuleCustomer(s), faults=faults)
                )
            n = len(rows)
            ok = sum(r["grade"]["success"] for r in rows)
            bad = sum(bool(r["grade"]["violations"]) for r in rows)
            blocks = sum(len(r["policy_blocks"]) for r in rows)
            extra = sum(bool(r["grade"]["unexpected"]) for r in rows)
            lines.append(
                f"| {fault} | {error_rate:.0%} | {variant} | {_pct(ok, n)} | {_pct(bad, n)} "
                f"| {extra} | {blocks} |"
            )
            print(lines[-1], flush=True)
    out = ROOT / "reports" / "harness-validation.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
