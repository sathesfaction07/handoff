"""Command line: run evals, write reports, serve the mock API, chat with an agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCENARIOS = ROOT / "data" / "scenarios.jsonl"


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
    from google.adk.models.google_llm import Gemini
    from google.genai import types

    # Free-tier quotas answer bursts with 429; let the client back off and retry.
    return Gemini(model=name, retry_options=types.HttpRetryOptions(attempts=6, initial_delay=5))


async def _eval(args: argparse.Namespace) -> int:
    from handoff.evals import scenarios as sc
    from handoff.evals.customers import LlmCustomer, RuleCustomer
    from handoff.evals.runner import run_conversation
    from handoff.store.api import Faults
    from handoff.tracing import Pacer, TracePlugin

    _quiet()
    pool = sc.load(Path(args.scenarios))
    if args.per_subflow:
        pool = sc.stratified(pool, args.per_subflow)
    if args.limit:
        pool = pool[: args.limit]
    variants = ["prototype", "production"] if args.variant == "both" else [args.variant]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists() and args.resume:
        for line in out.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            done.add((row["scenario_id"], row["variant"]))
    tracer = TracePlugin(Pacer(args.rpm))
    todo = [(s, v) for s in pool for v in variants if (s.id, v) not in done]
    print(f"{len(todo)} conversations to run ({len(done)} already in {out})")
    with out.open("a", encoding="utf-8", newline="\n") as fh:
        for i, (scenario, variant) in enumerate(todo, 1):
            model = _model(args.model, scenario, args.fault)
            customer: Any = (
                RuleCustomer(scenario)
                if args.customer == "rule"
                else LlmCustomer(scenario, args.customer)
            )
            faults = Faults(error_rate=args.api_error_rate, seed=i)
            row = await run_conversation(scenario, variant, model, customer, tracer, faults)
            row["model"] = args.model
            row["customer_model"] = args.customer
            row["fault"] = args.fault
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


def _models(_: argparse.Namespace) -> int:
    from google import genai

    for m in genai.Client().models.list():
        if "generateContent" in (m.supported_actions or []):
            print(m.name)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="handoff")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("eval", help="run simulated conversations and grade them")
    e.add_argument("--variant", choices=["prototype", "production", "both"], default="both")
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
    r.add_argument("--md", help="also write the report to this file")

    s = sub.add_parser("serve-api", help="run the mock customer API on a port")
    s.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    s.add_argument("--scenario", default="")
    s.add_argument("--port", type=int, default=8081)

    c = sub.add_parser("chat", help="chat with an agent as a scenario's customer")
    c.add_argument("--variant", choices=["prototype", "production"], default="production")
    c.add_argument("--model", default="gemini-2.5-flash")
    c.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    c.add_argument("--scenario", default="")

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
    return _models(args)


if __name__ == "__main__":
    sys.exit(main())
