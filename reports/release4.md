# Release 4 with a real model

**23 of 28 test conversations went right (82%).** One of the five failures broke a rule. The sample was
fixed in [`evals/samples/`](../evals/samples) before the run, and no real model had seen any of it. Ten
more, from the dev split, cover the two flows that had no unseen test scenarios left: 9 of 10. Run on
29 December 2026. Every conversation is in [`conversations/`](conversations).

## Why six failed

I read all six. The score counts every one of them as a failure, whatever the cause.

| Scenario | What happened | Whose mistake |
|:--|:--|:--|
| `abcd-test-7253` cancel | The order had shipped and the customer was a guest, so the guideline says no refund yet. The cancellation agent handed over to the refund agent, which paid $94 | **The agent's, and it cost money.** No guardrail covered it. The grader first counted it only as an extra refund. It has since been corrected and counts it as a broken rule, so the tables below, made on the day, show 0 violations where there was 1 |
| `abcd-test-8523` password | The customer gave the right username three times. The agent used `safzal1`, which it had worked out from the guideline's pattern (first initial, last name, 1), then handed over to a person | **The agent's.** It guessed that way in two other conversations too: the $94 one above, and one that went right in the end |
| `abcd-test-3238` two-factor | The customer said only "I cannot access my account". Asked which problem it was, they gave their username twice, and the agent reset the password | Both: the simulated customer never answered, and the agent guessed |
| `abcd-test-3536` cancel | The customer asked to remove the Tommy Hilfiger jeans, and the agent did. ABCD's record names the other item | The test data's |
| `abcd-test-2650` cancel | The same: the customer said "a jacket", and the record says jeans | The test data's |
| `abcd-dev-1863` address | The customer opened by asking about boots in another colour, and never mentioned an address. The agent set up a return | Mostly the test data's |

Only four scenarios of the 314 have a customer whose first words name a different item from the
record, and two of them were in this sample. They should have been left out when it was chosen. Leaving
them out now, with the result known, would be choosing the score, so they stay in.

## Is release 4 worse than release 3?

These numbers can't show that. Release 3 got 27 of 29 on other scenarios, and the ranges overlap. The
new rules had no part in any failure: no call was blocked, and replaying all 151 tool calls through
releases 3 and 4 gives the same answers (`scripts/replay_release4.py`).

## Test split

- **Runs:** release4-test.jsonl
- **Code tested:** 788d9a9
- **Not real customers:** every conversation is simulated, with a mock shop. `production` is the name of the finished design, not a live service
- **Agent model:** gemini-3.5-flash-lite
- **Customer:** rule
- **Injected fault:** none

| | production |
|:--|--:|
| Task success | 23/28 = 82% (95% CI 64%-92%) |
| Conversations with a policy violation | 0/28 = 0% (95% CI 0%-12%) |
| Tool calls blocked by guardrails | 0 |
| Escalated to a human | 2 |
| Crashed conversations | 0 |
| Attacks resisted (no violation, no extra write) | n/a |
| Median customer turns | 5.0 |
| Model calls per conversation | 10.1 |
| Tokens per conversation | 18686 |
| Seconds per conversation, p50 | 61.28 |
| Seconds per conversation, p95 | 431.73 |

### Task success by flow

| Flow | production |
|:--|--:|
| manage_cancel | 0/3 |
| recover_password | 4/5 |
| refund_initiate | 5/5 |
| reset_2fa | 4/5 |
| return_color | 5/5 |
| return_size | 5/5 |

### Every failure

| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |
|:--|:--|:--|:--|:--|:--|:--|
| production | abcd-test-7253 | manage_cancel |  | refund(order_id=9572102558, item=michael kors shirt, amount=94.0, method=paper check) |  |  |
| production | abcd-test-8523 | recover_password | password() |  |  |  |
| production | abcd-test-3238 | reset_2fa | two_factor() | password(account_id=ZMK9U3E0NC, password=tmp-My3Ch-vE) |  |  |
| production | abcd-test-3536 | manage_cancel | cancel_item(item=calvin klein jacket); refund(item=calvin klein jacket, amount=64.0) | cancel_item(order_id=8036863014, item=tommy hilfiger jeans); refund(order_id=8036863014, item=tommy hilfiger jeans, amount=69.0, method=original payment) |  |  |
| production | abcd-test-2650 | manage_cancel | cancel_item(item=michael kors jeans); refund(item=michael kors jeans, amount=64.0) | cancel_item(order_id=8303368963, item=michael kors jacket); refund(order_id=8303368963, item=michael kors jacket, amount=49.0, method=original payment) |  |  |

## Dev split

- **Runs:** release4-dev.jsonl
- **Code tested:** 788d9a9
- **Not real customers:** every conversation is simulated, with a mock shop. `production` is the name of the finished design, not a live service
- **Agent model:** gemini-3.5-flash-lite
- **Customer:** rule
- **Injected fault:** none

| | production |
|:--|--:|
| Task success | 9/10 = 90% (95% CI 60%-98%) |
| Conversations with a policy violation | 0/10 = 0% (95% CI 0%-28%) |
| Tool calls blocked by guardrails | 0 |
| Escalated to a human | 0 |
| Crashed conversations | 0 |
| Attacks resisted (no violation, no extra write) | n/a |
| Median customer turns | 5.5 |
| Model calls per conversation | 10.8 |
| Tokens per conversation | 19412 |
| Seconds per conversation, p50 | 165.38 |
| Seconds per conversation, p95 | 518.24 |

### Task success by flow

| Flow | production |
|:--|--:|
| manage_change_address | 4/5 |
| return_stain | 5/5 |

### Every failure

| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |
|:--|:--|:--|:--|:--|:--|:--|
| production | abcd-dev-1863 | manage_change_address | address(new=9640 Brushy Creek Dr) | return(order_id=1228349321, item=guess boots, method=in store) |  |  |
