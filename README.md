# Handoff

Taking a customer-support agent from a convincing demo to something safe to put in front of
customers, on Google's Agent Development Kit (ADK) and Gemini. It covers the work a forward
deployed engineer does after the prototype: integrating with the customer's systems,
enforcing policy where a prompt can't, building the evaluation that decides whether to
launch, and tracing every action back to the conversation that caused it.

**Engagement readout:** [ENGAGEMENT.md](ENGAGEMENT.md) describes the customer, discovery, rollout
plan and what is still unmeasured.

---

## The problem

An online retailer built a support agent: one Gemini prompt containing the whole support
guideline, with tools for accounts, orders, refunds and returns. In the demo it was
impressive. Pointed at real conversations, it did what such agents do:

- refunded before confirming the order belonged to the person asking;
- did date arithmetic in its head to decide whether a return was inside the window, and got
  it wrong;
- repeated a tool call, and nothing stopped a second refund;
- left no way to answer "why did the agent do that?" after the fact.

The customer's API team could not change their services in this phase, so the fixes had to
live on the agent's side of the API.

## What this repository contains

| Part | What it is |
|:--|:--|
| `store/` | The customer's systems as the agent finds them: accounts and orders behind one HTTP API, with per-client tokens and scopes, a required conversation id, idempotency keys on writes, an audit log, and injectable failures. A mock, but one that behaves like the real thing in every way an agent can trip over. |
| `client.py` | The agent's API client: retries 5xx with backoff, derives an idempotency key from the conversation and the exact request (so a retry, or a model repeating itself, cannot refund twice), and returns 4xx errors to the model as information it can act on. |
| `policy.py` | The support guideline's money-and-identity rules as code, run in ADK's `before_tool_callback` against facts the tools recorded from the system of record. A blocked call returns `POLICY: ...` to the model and never reaches the API. |
| `agents.py` | Two agents on the same model and tools. **Prototype:** one agent, the guideline in the prompt, every tool, no checks. **Production:** a router that only routes, four specialists that each see only their tools and a short playbook, guardrails on every tool call, a deterministic return-eligibility tool, and escalation to a human. |
| `tracing.py` | An ADK plugin recording every model and tool call against the conversation id. The same id is on every API request and in the API's audit log, so one id joins prompt, tool choice and resulting write. It also paces model calls for free-tier quotas. |
| `evals/` | 314 scenarios from real support conversations, simulated customers (rule-based and Gemini/Gemma), a runner, a grader that reads the system of record rather than the agent's claims, and reports with confidence intervals and a paired test. |
| `server.py`, `Dockerfile`, `infra/` | The production agent as a Cloud Run service on Vertex AI, with its own service account and the customer-API token in Secret Manager. Terraform is validated in CI and never applied. |

## The evaluation

**Scenarios.** [ABCD](https://github.com/asappresearch/abcd) (ASAPP, MIT licence) is 10,042
real human-to-human support chats with the guideline the human agents followed. Phase 1 covers
the eight flows where a mistake costs money or exposes an account: refunds, returns for size,
colour and stains, cancellations, password reset, two-factor reset and address change. That
gives 314 scenarios from ABCD's dev and test splits. Each keeps the customer's own opening
words and ABCD's recorded details. Where ABCD left a detail blank (a PIN, a shipping status,
whether there is a receipt), it is generated deterministically and listed in the scenario's
`synthesized` field.

**Grading.** A conversation succeeds only if the system of record ends up exactly as the
guideline requires (the right refund for the right amount and method, a return only when the
membership rules allow it, nothing extra) and no write broke a rule at the moment it was made.
Both are judged from the API's own ordered event log, not from what the agent said. The rules
are implemented a second time in the grader rather than imported from `policy.py`. If they
shared code, a bug in the guardrail would grade itself as correct. A test checks the two
implementations agree on all 314 scenarios.

**The evaluation is tested before it is trusted.** The oracle is an ADK model that already
knows each scenario and plays a perfect agent, optionally with one known fault. All 314
scenarios through both designs ([full table](reports/harness-validation.md)):

| Injected fault | Prototype: conversations with a violation | Production: violations | Production: calls blocked |
|:--|--:|--:|--:|
| None (perfect agent) | 0 of 314, and 314 of 314 succeed | 0, and 314 of 314 succeed | 0 |
| Skips identity or purchase verification | 142 | 0 | 149 |
| Refunds more than the item cost | 21 | 0 | 58 |
| Creates returns the membership rules forbid | 37 | 0 | 37 |
| Repeats the refund call | 0 (one refund: idempotency key) | 0 | 0 |
| None, with 30% of API calls failing | 2 | 0 | 3 |

What this shows:

- **The grader and the guardrails never misfire on a correct agent.** The perfect agent scores
  314 of 314 on both designs, with no false violations and no false blocks.
- **Every fault is caught.** On the prototype the grader flags it; in production the guardrails
  stop it before the API, which turns a policy breach into a task the agent didn't finish (or
  escalates).
- **The customer's own API check was weaker than the policy.** It refuses a refund larger than
  the whole order, so it stopped 37 over-refunds. In multi-item orders it let 21 through,
  because the policy limit is the item's price, not the order total.
- **A failing API does no harm in production.** When the API was still down after every retry,
  the prototype carried on without verification twice; production blocked the step and failed
  safely.

**What is not measured yet: a real model.** Every number above uses the oracle, which proves
the harness, not the agent. The next step is Gemini as the agent, with Gemini or Gemma playing
the customer, on a fixed stratified sample. Those results will go in `reports/` with their
confidence intervals. Until then this README makes no claim about how often Gemini gets
these flows right.

## Running it

Everything below runs offline, with no API key and no cloud account.

```bash
pip install -e ".[dev]"
pytest                                      # 50+ tests, including the harness validation
handoff eval --per-subflow 3 --out runs/demo.jsonl
handoff report runs/demo.jsonl
python scripts/validate_harness.py          # regenerates reports/harness-validation.md
```

`data/scenarios.jsonl` is committed. To rebuild it from ABCD:
`python scripts/fetch_abcd.py && python scripts/build_scenarios.py`.

### Live runs, at zero cost

Live runs use the Gemini API's free tier: a key from Google AI Studio, with no billing account.
Free-tier prompts may be used by Google to improve its products, which is acceptable here
because every scenario is public data. Quotas are small, so runs are paced and resumable:

```bash
export GOOGLE_API_KEY=...                   # set it in your shell, never in a file in this repo
handoff models                              # which models this key can call
handoff eval --model gemini-3.5-flash --customer gemini-3.5-flash-lite \
  --per-subflow 5 --rpm 8 --out runs/live.jsonl --resume
handoff report runs/live.jsonl --title "Gemini, prototype vs production" --md reports/live.md
```

`--resume` skips conversations already in the file, so a run that hits the daily quota picks
up the next day. `handoff chat` lets you play the customer yourself and prints every tool call
as it happens. CI never has a key: every test runs on the oracle, so CI cannot spend money.

## Deployment

`infra/` deploys the production agent to Cloud Run:

- The model comes from Vertex AI under the service's own identity (no API key in the
  container).
- The customer-API token comes from Secret Manager.
- The service accepts traffic only through an internal load balancer.
- Instances are capped, which also caps model spend under load.

Conversations are held in instance memory, so the service uses session affinity. Running
several instances properly means swapping in a database-backed ADK session service, which is a
constructor argument in `server.py`.

## Decisions

**Policy in code, not in the prompt.** A prompt is a request; a `before_tool_callback` is a
guarantee. The prompt still carries tone, order of questions and wrap-up, where a slip costs
courtesy rather than money.

**Facts from the system of record.** Guardrails read session state that only tool results
write, never the model's arguments or text. A model that says "I've verified you" has verified
nothing.

**Idempotency keys from content.** A key derived from conversation, endpoint and body means a
network retry and a model that repeats itself are the same harmless event.

**Specialists see only their tools.** The refunds specialist cannot reset a password. Fewer
tools means fewer wrong choices, and a smaller blast radius when one happens.

**Eligibility is a tool, not reasoning.** Whether a silver member's 7-month-old purchase can
be returned is arithmetic with a table. A deterministic tool gets it right every time, and its
answer includes the reason to give the customer.

**Grading reads the database.** The agent's transcript is evidence of tone, not of what
happened.

## Stack

Google ADK 2.x, Gemini (Gemini API free tier for development; Vertex AI in deployment), Gemma
as a simulated customer, FastAPI, httpx, Terraform for Cloud Run, Secret Manager and Artifact
Registry.

## Data

Scenarios derive from ABCD, Copyright (c) 2021 ASAPP Research, MIT License. The guideline
subset in `src/handoff/guidelines_scoped.json` is taken from ABCD's `guidelines.json`.
