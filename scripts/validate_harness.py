"""Run the oracle agent with every injected fault over every scenario, on both designs, and
write reports/harness-validation.md. No model and no network: this proves the evaluation
detects what it claims to detect before any real model's results are trusted to it."""

import asyncio
import logging
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from handoff.cli import _code_version
from handoff.evals import scenarios as sc
from handoff.evals.customers import RuleCustomer
from handoff.evals.oracle import FAULTS, OracleLlm
from handoff.evals.report import wilson
from handoff.evals.runner import run_conversation
from handoff.store.api import Faults

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "data" / "scenarios.jsonl"
CASES = [(f, 0.0) for f in FAULTS] + [("none", 0.3)]
BEFORE = {"wrong_item": ("production_v2",), "other_route": ("production_v4",)}
WORKERS = min(6, os.cpu_count() or 1)  # each row of the table is independent of the others


def _pct(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k}/{n} ({lo:.0%}-{hi:.0%})"


async def _measure(fault: str, error_rate: float, variant: str) -> str:
    logging.getLogger("google_adk").setLevel(logging.ERROR)
    rows = []
    for i, s in enumerate(sc.load(SCENARIOS)):
        model = OracleLlm(model="oracle", scenario=s, fault=fault)
        faults = Faults(error_rate=error_rate, seed=i)
        rows.append(await run_conversation(s, variant, model, RuleCustomer(s), faults=faults))
    n = len(rows)
    ok = sum(r["grade"]["success"] for r in rows)
    bad = sum(bool(r["grade"]["violations"]) for r in rows)
    blocks = sum(len(r["policy_blocks"]) for r in rows)
    extra = sum(bool(r["grade"]["unexpected"]) for r in rows)
    return (
        f"| {fault} | {error_rate:.0%} | {variant} | {_pct(ok, n)} | {_pct(bad, n)} "
        f"| {extra} | {blocks} |"
    )


def _row(fault: str, error_rate: float, variant: str) -> str:
    return asyncio.run(_measure(fault, error_rate, variant))


def main() -> int:
    scenarios = len(sc.load(SCENARIOS))
    lines = [
        "# Harness validation",
        "",
        "The oracle is a scripted model that already knows each scenario. With no fault it is a",
        "perfect agent; each fault makes it misbehave in one known way. Every row is all",
        f"{scenarios} scenarios through the real agents, tools, API and grader, with the",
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
    rows = [
        (fault, error_rate, variant)
        for fault, error_rate in CASES
        # Where a release was built to stop a fault, the release before it runs beside it.
        for variant in ("prototype", *BEFORE.get(fault, ()), "production")
    ]
    with ProcessPoolExecutor(WORKERS) as pool:
        for line in pool.map(_row, *zip(*rows, strict=True)):
            lines.append(line)
            print(line, flush=True)
    out = ROOT / "reports" / "harness-validation.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
