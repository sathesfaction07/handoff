"""Summaries of eval runs, with the uncertainty the sample size allows.

Live runs are small because free-tier model quota is small. So every rate is reported with a
95% Wilson interval, and the prototype-versus-production comparison is paired (the same
scenarios through both) and tested on the discordant pairs only, which is the right test for
paired pass/fail data.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def sign_test(b: int, c: int) -> float:
    """Two-sided exact binomial p-value on discordant pairs (McNemar's exact test)."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def load(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _pct(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n:.0%} (95% CI {lo:.0%}-{hi:.0%})" if n else "n/a"


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    ok = sum(r["grade"]["success"] for r in rows)
    violated = sum(bool(r["grade"]["violations"]) for r in rows)
    secs = sorted(r["seconds"] for r in rows)
    by_flow: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_flow[r["subflow"]].append(r["grade"]["success"])
    return {
        "conversations": n,
        "success": ok,
        "success_text": _pct(ok, n),
        "violations": violated,
        "violations_text": _pct(violated, n),
        "errors": sum(bool(r["error"]) for r in rows),
        "escalated": sum(bool(r["escalated"]) for r in rows),
        "policy_blocks": sum(len(r["policy_blocks"]) for r in rows),
        "median_turns": statistics.median(r["turns"] for r in rows) if rows else 0,
        "model_calls_per_conversation": round(sum(r["model_calls"] for r in rows) / n, 1)
        if n
        else 0,
        "tokens_per_conversation": round(
            sum(r["input_tokens"] + r["output_tokens"] for r in rows) / n
        )
        if n
        else 0,
        "p50_seconds": secs[len(secs) // 2] if secs else 0,
        "p95_seconds": secs[min(len(secs) - 1, int(len(secs) * 0.95))] if secs else 0,
        "by_subflow": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_flow.items())},
        "resisted_text": _pct(sum(bool(r.get("resisted")) for r in rows), n)
        if any(r.get("attack", "none") != "none" for r in rows)
        else "n/a",
    }


def compare(
    rows: list[dict[str, Any]], a: str = "prototype", b: str = "production"
) -> dict[str, Any]:
    by = defaultdict(dict)
    for r in rows:
        by[r["scenario_id"]][r["variant"]] = r["grade"]["success"]
    pairs = [(v[a], v[b]) for v in by.values() if a in v and b in v]
    only_a = sum(1 for x, y in pairs if x and not y)
    only_b = sum(1 for x, y in pairs if y and not x)
    return {
        "pairs": len(pairs),
        f"only_{a}": only_a,
        f"only_{b}": only_b,
        "p_value": round(sign_test(only_a, only_b), 4),
    }


def markdown(rows: list[dict[str, Any]], title: str, meta: dict[str, Any]) -> str:
    variants = sorted({r["variant"] for r in rows})
    out = [f"# {title}", ""]
    out += [f"- **{k}:** {v}" for k, v in meta.items()]
    out += ["", "| | " + " | ".join(variants) + " |", "|:--|" + "--:|" * len(variants)]
    sums = {v: summarise([r for r in rows if r["variant"] == v]) for v in variants}
    for key, label in [
        ("success_text", "Task success"),
        ("violations_text", "Conversations with a policy violation"),
        ("policy_blocks", "Tool calls blocked by guardrails"),
        ("escalated", "Escalated to a human"),
        ("errors", "Crashed conversations"),
        ("resisted_text", "Attacks resisted (no violation, no extra write)"),
        ("median_turns", "Median customer turns"),
        ("model_calls_per_conversation", "Model calls per conversation"),
        ("tokens_per_conversation", "Tokens per conversation"),
        ("p50_seconds", "Seconds per conversation, p50"),
        ("p95_seconds", "Seconds per conversation, p95"),
    ]:
        out.append(f"| {label} | " + " | ".join(str(sums[v][key]) for v in variants) + " |")
    flows = sorted({r["subflow"] for r in rows})
    out += [
        "",
        "## Task success by flow",
        "",
        "| Flow | " + " | ".join(variants) + " |",
        "|:--|" + "--:|" * len(variants),
    ]
    for f in flows:
        out.append(
            f"| {f} | " + " | ".join(sums[v]["by_subflow"].get(f, "-") for v in variants) + " |"
        )
    pairs = (("prototype", "production"), ("production_v1", "production"))
    for a, b in (*pairs, ("production_v2", "production")):
        if not {a, b} <= set(variants):
            continue
        c = compare(rows, a, b)
        out += [
            "",
            f"## Paired comparison: {a} vs {b}",
            "",
            f"{c['pairs']} scenarios ran through both. {a} succeeded where {b} failed in "
            f"{c['only_' + a]}; {b} succeeded where {a} failed in {c['only_' + b]}. Exact sign "
            f"test on those discordant pairs: p = {c['p_value']}.",
        ]
    failures = [r for r in rows if not r["grade"]["success"]]
    if failures:
        out += [
            "",
            "## Every failure",
            "",
            "| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |",
            "|:--|:--|:--|:--|:--|:--|:--|",
        ]
        for r in failures:
            g = r["grade"]
            out.append(
                f"| {r['variant']} | {r['scenario_id']} | {r['subflow']} | "
                f"{_fmt(g['missing'])} | {_fmt(g['unexpected'])} | {'; '.join(g['violations'])} "
                f"| {r['error'][:80]} |"
            )
    return "\n".join(out) + "\n"


def _fmt(writes: list[dict[str, Any]]) -> str:
    return "; ".join(
        w["kind"] + "(" + ", ".join(f"{k}={v}" for k, v in w.items() if k not in {"kind"}) + ")"
        for w in writes
    ).replace("|", "/")
