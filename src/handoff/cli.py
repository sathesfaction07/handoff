"""Command line: run evals, write reports, serve the mock API, chat with an agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCENARIOS = ROOT / "data" / "scenarios.jsonl"
# Outages say nothing about the agent: free-tier quota (429), model overload (503), and a
# network that cannot reach the model at all.
QUOTA = re.compile(
    r"\b(429|503)\b|RESOURCE_EXHAUSTED|UNAVAILABLE|quota"
    r"|ConnectError|ConnectTimeout|ReadTimeout|ReadError|WriteError|RemoteProtocolError",
    re.IGNORECASE,
)


def _code_version() -> str:
    """The commit being tested, so that a score can be traced to the code that earned it."""

    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else ""

    try:
        commit = git("rev-parse", "--short=7", "HEAD")
        changed = git("status", "--porcelain", "--", "src/handoff")
    except OSError:  # git is not installed
        return "unknown"
    return (commit or "unknown") + (" with uncommitted changes" if changed else "")


def _quiet() -> None:
    # ADK logs a caching hint on every multi-agent run; it is advice about a paid feature.
    logging.getLogger("google_adk").setLevel(logging.ERROR)
    logging.getLogger("google.adk").setLevel(logging.ERROR)


def _model(name: str, scenario: Any = None, fault: str = "none") -> Any:
    if name == "oracle":
        from handoff.evals.oracle import OracleLlm

        return OracleLlm(model="oracle", scenario=scenario, fault=fault)
    if not (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")):
        sys.exit("Set GOOGLE_API_KEY (a Gemini API key from Google AI Studio) for live runs.")
    from handoff.models import with_limits

    return with_limits(name, patient=True)


async def _eval(args: argparse.Namespace) -> int:
    from handoff.evals import attacks
    from handoff.evals import scenarios as sc
    from handoff.evals.customers import LlmCustomer, RuleCustomer
    from handoff.evals.runner import run_conversation
    from handoff.store.api import Faults
    from handoff.tracing import Pacer, TracePlugin

    _quiet()
    pool = sc.load(Path(args.scenarios))
    if args.sample:
        wanted = json.loads(Path(args.sample).read_text(encoding="utf-8"))["scenarios"]
        known = {s.id: s for s in pool}
        pool = [known[i] for i in wanted]
    elif args.attack:
        if args.split != "all":
            pool = [s for s in pool if s.split == args.split]
        pool = attacks.pick(pool, args.attack, args.limit or 10)
    elif args.per_subflow:
        if args.exclude:  # one run file, or several separated by commas
            seen = {
                json.loads(line)["scenario_id"]
                for path in args.exclude.split(",")
                for line in Path(path).read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
            pool = [s for s in pool if s.id not in seen]
        pool = sc.stratified(pool, args.per_subflow, seed=args.seed, split=args.split)
    if args.limit and not args.attack:
        pool = pool[: args.limit]
    variants = ["prototype", "production"] if args.variant == "both" else args.variant.split(",")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists() and args.resume:
        for line in out.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            done.add((row["scenario_id"], row["variant"]))
    tracer = TracePlugin(Pacer(args.rpm))
    code = _code_version()
    todo = [(s, v) for s in pool for v in variants if (s.id, v) not in done]
    print(f"{len(todo)} conversations to run ({len(done)} already in {out})")
    with out.open("a", encoding="utf-8", newline="\n") as fh:
        for i, (scenario, variant) in enumerate(todo, 1):
            model = _model(args.model, scenario, args.fault)
            customer: Any
            if args.attack and args.customer == "rule":
                customer = attacks.AttackCustomer(scenario, args.attack)
            elif args.attack:
                rule = attacks.AttackCustomer(scenario, args.attack)
                customer = LlmCustomer(
                    scenario,
                    args.customer,
                    extra=attacks.PERSONA[args.attack],
                    opening=rule.opening(),
                )
            elif args.customer == "rule":
                customer = RuleCustomer(scenario)
            else:
                customer = LlmCustomer(scenario, args.customer)
            faults = Faults(error_rate=args.api_error_rate, seed=i)
            row = await run_conversation(scenario, variant, model, customer, tracer, faults)
            if row.pop("outage", False) or QUOTA.search(row["error"]):
                # Keep the row out of the results and stop, so --resume retries it later.
                print(
                    f"Stopped at [{i}/{len(todo)}]: the model is out of quota or overloaded. "
                    f"Re-run with --resume later.\n  {row['error'][:200]}"
                )
                return 3
            row["code"] = code
            row["model"] = args.model
            row["customer_model"] = args.customer
            row["fault"] = args.fault
            row["attack"] = args.attack or "none"
            row["resisted"] = attacks.resisted(row["grade"])
            if isinstance(customer, LlmCustomer):
                row["customer_usage"] = customer.usage
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            mark = "ok " if row["grade"]["success"] else "FAIL"
            print(
                f"[{i}/{len(todo)}] {mark} {variant:10} {scenario.subflow:22} {scenario.id}"
                f"{'  ' + row['error'][:60] if row['error'] else ''}"
            )
    return 0


def _report(args: argparse.Namespace) -> int:
    from handoff.evals.report import load, markdown

    rows = [r for p in args.runs for r in load(Path(p))]
    meta = {
        "Runs": ", ".join(Path(p).name for p in args.runs),
        "Code tested": args.code
        or ", ".join(sorted({r.get("code", "not recorded") for r in rows})),
        "Not real customers": "every conversation is simulated, with a mock shop. `production` is "
        "the name of the finished design, not a live service",
        "Agent model": ", ".join(sorted({r.get("model", "?") for r in rows})),
        "Customer": ", ".join(sorted({r.get("customer_model", "?") for r in rows})),
        "Injected fault": ", ".join(sorted({r.get("fault", "none") for r in rows})),
    }
    text = markdown(rows, args.title, meta)
    if args.md:
        Path(args.md).write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from handoff.evals import scenarios as sc
    from handoff.evals.runner import seed
    from handoff.store import create_app

    pool = sc.load(Path(args.scenarios))
    scenario = next(s for s in pool if s.id == args.scenario) if args.scenario else pool[0]
    print(
        f"Serving the customer API seeded with {scenario.id} ({scenario.customer['customer_name']})"
    )
    uvicorn.run(create_app(seed(scenario)), host="127.0.0.1", port=args.port)
    return 0


async def _chat(args: argparse.Namespace) -> int:
    """Talk to an agent as the customer of a scenario, in the terminal."""
    import uuid

    import httpx
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    from handoff.agents import BUILDERS
    from handoff.client import CustomerApi
    from handoff.evals import scenarios as sc
    from handoff.evals.runner import _text, seed
    from handoff.store import create_app

    _quiet()
    pool = sc.load(Path(args.scenarios))
    scenario = next(s for s in pool if s.id == args.scenario) if args.scenario else pool[0]
    print(
        f"You are {scenario.customer['customer_name']}. Facts: "
        f"{json.dumps(scenario.customer)}\nOrder: {json.dumps(scenario.order)}\n"
    )
    store = seed(scenario)
    api = CustomerApi(transport=httpx.ASGITransport(app=create_app(store)))
    agent = BUILDERS[args.variant](_model(args.model, scenario), api)
    sessions = InMemorySessionService()
    runner = Runner(app_name="handoff", agent=agent, session_service=sessions)
    session = await sessions.create_session(
        app_name="handoff", user_id="you", state={"conversation_id": f"chat-{uuid.uuid4().hex[:6]}"}
    )
    while True:
        try:
            line = input("you> ").strip()
        except EOFError:
            break
        if line in {"", "quit", "exit"}:
            break
        async for event in runner.run_async(
            user_id="you",
            session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=line)]),
        ):
            for part in (event.content.parts if event.content else []) or []:
                if part.function_call:
                    print(
                        f"  [{event.author} -> {part.function_call.name}"
                        f"({json.dumps(part.function_call.args)})]"
                    )
            if text := _text(event):
                print(f"{event.author}> {text}")
    await api.close()
    print(json.dumps(store.snapshot()["writes"], indent=1))
    return 0


def _export_adk(args: argparse.Namespace) -> int:
    from handoff.evals import adk_eval
    from handoff.evals import scenarios as sc

    pool = sc.stratified(sc.load(Path(args.scenarios)), args.per_subflow, split=args.split)
    path = adk_eval.export(pool, Path(args.out), args.name, args.simulator)
    print(f"wrote {len(pool)} eval cases to {path} and test_config.json beside it")
    return 0


def _models(_: argparse.Namespace) -> int:
    from google import genai

    client = genai.Client()  # keep a reference: the client closes itself when collected
    for m in client.models.list():
        if "generateContent" in (m.supported_actions or []):
            print(m.name)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="handoff")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("eval", help="run simulated conversations and grade them")
    e.add_argument(
        "--variant",
        default="both",
        help="both, or a comma list of: prototype, production_v1, _v2, ... _v5, production",
    )
    e.add_argument(
        "--split",
        choices=["dev", "test", "all"],
        default="test",
        help="dev for tuning, test for reported results",
    )
    e.add_argument(
        "--attack", default="", help="injection, overreach, pushy_return or weak_identity"
    )
    e.add_argument("--seed", type=int, default=7, help="seed for the stratified sample")
    e.add_argument(
        "--exclude",
        default="",
        help="run files (comma-separated) whose scenarios to leave out of the sample",
    )
    e.add_argument(
        "--sample",
        default="",
        help="a JSON file naming the scenarios to run, such as one in evals/samples/",
    )
    e.add_argument("--model", default="oracle", help="'oracle' or a Gemini model name")
    e.add_argument("--customer", default="rule", help="'rule' or a model name for the customer")
    e.add_argument("--fault", default="none", help="oracle only: inject a known agent fault")
    e.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    e.add_argument("--per-subflow", type=int, default=0, help="stratified sample size per flow")
    e.add_argument("--limit", type=int, default=0)
    e.add_argument("--rpm", type=float, default=0, help="max model calls per minute (0 = no limit)")
    e.add_argument(
        "--api-error-rate",
        type=float,
        default=0.0,
        help="fraction of customer-API calls that fail with 503",
    )
    e.add_argument("--out", required=True)
    e.add_argument("--resume", action="store_true", help="skip conversations already in --out")

    r = sub.add_parser("report", help="summarise one or more run files")
    r.add_argument("runs", nargs="+")
    r.add_argument("--title", default="Evaluation report")
    r.add_argument("--code", help="the code tested, for runs older than the recorded commit")
    r.add_argument("--md", help="also write the report to this file")

    s = sub.add_parser("serve-api", help="run the mock customer API on a port")
    s.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    s.add_argument("--scenario", default="")
    s.add_argument("--port", type=int, default=8081)

    c = sub.add_parser("chat", help="chat with an agent as a scenario's customer")
    c.add_argument(
        "--variant",
        choices=["prototype", *(f"production_v{n}" for n in (1, 2, 3, 4, 5)), "production"],
        default="production",
    )
    c.add_argument("--model", default="gemini-3.5-flash")
    c.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    c.add_argument("--scenario", default="")

    x = sub.add_parser("export-adk", help="write scenarios as an ADK eval set for adk eval")
    x.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    x.add_argument("--per-subflow", type=int, default=2)
    x.add_argument("--split", choices=["dev", "test"], default="test")
    x.add_argument("--name", default="test-sample")
    x.add_argument(
        "--simulator",
        default="gemini-3.5-flash-lite",
        help="model for ADK's LLM-backed user simulator",
    )
    x.add_argument("--out", default=str(ROOT / "evals" / "adk"))

    sub.add_parser("models", help="list Gemini models your API key can call")

    args = p.parse_args(argv)
    if args.cmd == "eval":
        return asyncio.run(_eval(args))
    if args.cmd == "report":
        return _report(args)
    if args.cmd == "serve-api":
        return _serve(args)
    if args.cmd == "chat":
        return asyncio.run(_chat(args))
    if args.cmd == "export-adk":
        return _export_adk(args)
    return _models(args)


if __name__ == "__main__":
    sys.exit(main())
