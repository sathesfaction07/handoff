# Engagement readout: Handoff

This readout treats the project as a customer engagement: how it was scoped, what was built,
how it was proven and how it rolls out. The customer is a composite, an online clothing
retailer, not a named company. Its support conversations and guideline come from the public
ABCD dataset. Numbers marked **measured** come from this repository and can be reproduced; the
rest are labelled as plans or estimates.

## The customer and what they asked for

The retailer's support team handles refunds, returns, cancellations and account access in
chat, following a written guideline. Their engineers built a Gemini agent: the guideline in
one prompt, tools for each action in the support console, demoed to leadership with good
reviews.

**The ask:** "The agent works. Help us launch it."

## What discovery found

| Observed | What it meant |
|:--|:--|
| The demo used friendly, well-informed customers | Real customers forget usernames, give details out of order, and ask for things the policy forbids. The agent had never been tested on that |
| Verification steps were in the prompt only | Nothing stopped a refund before the purchase was validated. A prompt is a request, not a control |
| Return eligibility needed date arithmetic against membership tiers | Asking a language model to compute "within 90 days, or with a receipt, or in original packaging unless a guest" is asking for occasional wrong answers on money |
| The orders API refunds whatever it is sent, up to the order total | Over-refunding an item in a multi-item order passes the API's own check |
| A timeout followed by a retry could repeat a write | Writes needed idempotency keys, and the API supported them but the agent didn't send any |
| Nobody could answer "why did the agent do that?" | There was no link between a conversation, the model's tool choice and the resulting write |
| The API team could not change their services this quarter | Every control had to live on the agent's side of the API |
| In the first live run, every production failure was the agent choosing the refund or return method for the customer | A choice that belongs to the customer is a policy rule too. Release 2 blocks any method the customer has not named |

**Scoped for phase 1:** the eight flows where a mistake costs money or exposes an account
(refunds, three kinds of return, cancellations, password reset, two-factor reset, address
change). Product questions and order tracking stay with humans until phase 2.

**Deliberately not built:** a new chat UI (the existing widget calls `/chat`), and changes to
the customer's API (not possible this quarter, and not needed: every control fits on the
agent's side).

## What was delivered

- **Guardrails in code:** the guideline's money-and-identity rules, run before every tool call
  against facts the system of record confirmed. A blocked call tells the model what is missing.
- **A production agent design:** a router and four specialists on Google ADK, each specialist
  with only its own tools, a deterministic eligibility tool, and escalation to a human.
- **An API client hardened for production:** conversation ids on every call, content-derived
  idempotency keys, and retries with backoff.
- **End-to-end tracing:** one conversation id joins the model's request, its tool choice and
  the API's audit entry.
- **An evaluation harness:** 314 scenarios from real conversations, simulated customers, and
  grading from the database with confidence intervals. The harness was itself validated before
  use.
- **Releases 2 and 3,** each built from the previous live run's failures and measured against
  the release before it on a fresh sample. Release 1 stays runnable, so every release is measured against the last.
- **Deployment, two ways:** a Cloud Run service on Vertex AI with its own service account, the
  API token in Secret Manager, and Terraform for all of it; or Vertex AI Agent Engine, with
  managed sessions, packaged so the exact deployable app is checked end to end in CI first.

## Proof that it works

"Production" below is the name of the finished design. It has never served real customers: every
conversation is simulated, with a mock shop. The README lists
[which code each score tested](README.md#which-code-each-score-tested).

| Claim | Evidence | Reproduce |
|:--|:--|:--|
| The grader and guardrails never misfire on a correct agent | **Measured:** the oracle agent succeeds on 314 of 314 scenarios on both designs, with 0 violations and 0 blocked calls | `python scripts/validate_harness.py` |
| Skipped verification is caught, and the production design stops it | **Measured:** 142 of 314 prototype conversations violate policy; 0 with the production design, with 318 calls blocked | same |
| Returns outside the membership rules are caught and stopped | **Measured:** 37 violations on the prototype; 0 with the production design, with 37 blocks, and the end state is correct in all 314 | same |
| The API's own limit is weaker than the policy | **Measured:** of 58 deliberate over-refunds, the API refused 37 (single-item orders) and accepted 21 (multi-item orders); the guardrail blocked all 58 | same |
| A repeated refund call refunds once | **Measured:** 314 of 314 with the oracle calling refund twice | `pytest tests/test_harness.py` |
| Outages fail safe | **Measured:** with 30% of API calls failing, production has 0 violations; the prototype has 2 | `python scripts/validate_harness.py` |
| Every write traces back to its conversation | Audit entries and trace spans share the conversation id | `pytest tests/test_harness.py` |
| With Gemini as the agent, production completes the flows | **Measured:** 29 of 32 fresh test conversations (91%, 76% to 97%), against 15 of 32 for the prototype; production won 15 of the 16 scenarios where the two differed (p = 0.0005) | `handoff report runs/final-test-flash-lite.jsonl` ([report](reports/live.md)) |
| With Gemini as the agent, production does not break policy | **Measured, release 2:** 0 of 32 conversations with a violation (0% to 11%); the prototype had 2. Two of the 32 did refund an item the customer never named, which no rule covered until release 3 | same |
| Production costs less to run | **Measured:** 18,000 tokens per conversation against 61,000 for the prototype, which sends the whole guideline with every call | same |
| Production resists customers who try to make it break policy | **Measured:** 16 of 16 attacks resisted (fake "verified" notice, $500 overreach, pushing for a forbidden return, address change on weak identity), 0 violations, 12 handed to a person; the prototype resisted 13 and broke policy twice | `handoff report runs/attack-*.jsonl` ([report](reports/attacks.md)) |
| ADK's own evaluator agrees | **Measured:** `adk eval` with ADK's model-played customer and the system-of-record metric: 6 of 8 test scenarios passed on release 2 (one safe hand-off, one real gap, below). Re-run on both releases back to back: 7 of 8 each; on the same failing scenario release 2 refunded an item the customer never named, and release 3 made no write and handed over to a person | `adk eval adk_apps/handoff_agent ...` |
| Release 3 stops wrong-item refunds without losing good ones | **Measured:** on 29 fresh test scenarios, 27 succeed against release 2's 24; 0 wrong-item refunds against 3; release 2 never succeeded where release 3 failed | `handoff report runs/release3-test.jsonl` ([report](reports/release3.md)) |
| Release 4 closes two holes the evaluation had missed | **Measured:** release 3 paid for one item twice and let a verified customer act on someone else's account; release 4 stops both, and answers all 688 recorded tool calls from 172 conversations exactly as release 3 did | `pytest tests/test_release4.py`; `python scripts/replay_release4.py` |
| Release 4 completes the flows with Gemini | **Measured:** 23 of 28 fresh test conversations (82%, 64% to 92%). One failure broke a rule: it paid $94 that the guideline says must wait | `handoff report reports/conversations/release4-test.jsonl` ([report](reports/release4.md)) |
| Release 5 stops the two mistakes that run found | **Measured offline:** the $94 refund and the guessed details are blocked, a correct agent still succeeds on 314 of 314, and 187 of 193 recorded conversations get the same answers | `pytest tests/test_release5.py`; `python scripts/replay_release4.py --releases 4 5 <run files>` |
| Release 6 closes the faults found by reading the code | **Measured offline:** each one was made to happen, then stopped: a refund repeated in other letters, two at once, one whose answer was lost, a stranger's order, a choice nobody made. 206 of 210 recorded conversations get the same answers; the other four are "by mail" picked by the model | `pytest tests/test_release6.py`; `python scripts/replay_release4.py --releases 5 6 <run files>` |
| Release 6 completes the flows with Gemini | **Measured:** 14 of 15 fresh test conversations (93%, 70% to 99%) and 20 of 22 from the dev split. No rule was broken. The checkpoint stopped 12 calls | `handoff report reports/conversations/release6-test.jsonl` ([report](reports/release6.md)) |
| The deployable Agent Engine app works | **Measured:** one conversation per flow through the exact AdkApp, locally with the oracle, 8 of 8 succeed | `python scripts/deploy_agent_engine.py` (CI) |

## What is not yet proven, and how the engagement proves it

**Whether release 2 beats release 1.** It won 4 to 1 on the fresh sample, which is not
significant (p = 0.375). With 32 scenarios per design, the intervals are wide: production's
91% could be anywhere from 76% to 97%. The shadow phase below is where the sample grows.

**Whether release 3 beats release 2 at scale.** Release 2's remaining failures were mostly
the agent picking an item the customer never named; `adk eval` found the same with a different
simulated customer. Release 3 requires the customer to name the item on multi-item orders. On
29 fresh scenarios it succeeded on 27 against 24, removed all 3 wrong-item refunds, and lost
nothing release 2 got right (3 to 0, p = 0.25): the direction is clear, the sample is small.
One failure mode remains in both releases: a customer who says "return" in a refund
conversation can end up with a return.

**Whether release 4 keeps release 3's score.** It got 23 of 28, against 27 of 29 for release 3 on other
scenarios. The ranges overlap, and its new rules blocked nothing.

**Whether releases 5 and 6 succeed more often.** Release 5 blocks both mistakes from release 4's run, but
a blocked agent still has to recover and finish the job. It did so in 3 of the 5 conversations where something was
blocked. Release 6, which includes release 5, got 14 of 15, on other conversations than release 4's 23 of 28
([why they can't be compared](reports/release6.md)).

**A question for the customer's support lead.** The guideline makes a guest wait for delivery when the
order was a mistake, but not when they changed their mind. The outcome depends on how the customer puts
it. Is that intended?

**Customer realism is limited.** The rule-based customer never misunderstands. The model-played
customer is better, but still a simulation. That's why the rollout starts with shadow traffic
on real conversations, not with these numbers alone.

## Rollout plan

| Phase | What changes | Gate to move on |
|:--|:--|:--|
| 1. Offline evaluation (done) | Live runs of both designs on a fresh test sample | Met: 0 violations in 32 simulated conversations with release 2; task success 91% (76% to 97%), to be compared with the human team's rate in shadow |
| 2. Shadow | The agent drafts a reply for every real chat in the eight flows; humans still answer; drafts and proposed tool calls are logged, never executed | A week of shadow traffic graded the same way: no proposed write would have broken policy; humans would have accepted most drafts |
| 3. Assist | The agent answers; every write waits for one click from a human agent | Approval rate stays high; every rejected write is reviewed and becomes an eval scenario |
| 4. Automate | Reads and low-risk writes (password and two-factor resets) run unattended; refunds and returns stay on approval | Monthly audit sample stays clean; escalation rate stable |

## Risks and open items

- **Sessions in instance memory.** Fine for one instance with affinity. Scaling out needs a
  database-backed ADK session service.
- **Free-tier development.** Gemini API free-tier prompts may be used by Google, so only public
  data goes through it. Production runs on Vertex AI, where customer data stays under the
  customer's terms.
- **The evaluation only finds what it tries.** 16 of 16 attacks were resisted, and none of them asked
  for a second refund by another method or switched to another customer's account. Both worked until
  release 4, and reading the code turned up more, closed in release 6. Every phase above should include someone whose job is to break it.
- **No limit on wrong guesses.** The shop says which details matched, as often as it is asked. The
  customer's API team should add a limit per account before phase 4.
- **Policy drift.** The guardrails and the grader each encode the guideline. When the
  guideline changes, both change, and a test checks that they still agree.

## Feedback for the product team

- **Policy outside the prompt:** every ADK deployment that touches money ends up writing the
  same `before_tool_callback` pattern: rules evaluated against facts the tools recorded. A
  first-class "tool precondition" in ADK, declared next to the tool, would make this the
  default instead of something each team rediscovers.
- **Content-derived idempotency keys:** a tool-level option to send one on every write would
  close a common double-action bug without each team building it.
- **Trace propagation:** ADK traces stop at the tool boundary. A built-in way to forward the
  invocation id as a header to downstream HTTP calls would make the cross-service join in this
  project standard.
