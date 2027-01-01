# Releases 5 and 6 with a real model

**14 of 15 test conversations went right (93%), and 20 of 22 from the dev split (91%).** None of the 37 broke a rule.
The samples were fixed in [`evals/samples/`](../evals/samples) on 29 December 2026, before any run, and no real
model had seen any of them. Every conversation was held once, on 1 January 2027, with the code of release 6, which
includes release 5. Nothing was changed for it or after it. Every conversation is in [`conversations/`](conversations).

## Is it better than release 4?

**These numbers can't show that.** Release 4 got 23 of 28, but on other conversations:

- This test sample has only three kinds of request, because the test split had run out of the others. On the same three
  kinds, release 4 got 13 of 15.
- The four conversations whose customer names a different item from ABCD's record were left out this time. Two of them
  counted against release 4.

What can be said: release 4 paid $94 that the shop's rules say must wait. Nothing like that happened here.

## Why three failed

I read all three. The score counts every one of them as a failure, whatever the cause.

| Scenario | What happened | Whose mistake |
|:--|:--|:--|
| `abcd-dev-8991` cancel | The customer wanted "the second item" removed. The agent took that to be the shirt, second on its list, and tried four times to cancel or refund it. The checkpoint stopped all four, and the agent handed over to a person. ABCD's record says the jacket | **The agent's.** It should have asked which item. Without the checkpoint, the wrong item would have been cancelled |
| `abcd-dev-8054` refund | The customer wrote "I bought a pair of boots and wanted to return them", and the agent set up a return. The record says a refund | Both: the words fit either, and the agent didn't ask. This has been a known gap since release 2 |
| `abcd-test-2100` password | The password was reset correctly. Then the customer said "The new address is 6107 Kennedy St.", and the agent changed the address after checking who they were. The record has only the password | Mostly the simulated customer's |

## What the checkpoint stopped

It stopped 12 calls in 5 conversations, and 3 of the 5 still ended well.

- **Made-up details, 3 calls:** in `abcd-test-2100` the agent tried to prove who the customer was with an email address,
  a phone number and a zip code that nobody had given it. Release 5 added that rule. After the third stop the agent asked for
  the real ones.
- **An item the customer hadn't named, 9 calls,** in four conversations. In three of them the agent went on to get it right.

Four conversations were handed to a person. One is the cancellation above. The other three were right to be: the return
was too late, and the customer had neither the receipt nor the packaging.

## Test split

- **Runs:** release6-test.jsonl
- **Code tested:** 9ba7154
- **Not real customers:** every conversation is simulated, with a mock shop. `production` is the name of the finished design, not a live service
- **Agent model:** gemini-3.5-flash-lite
- **Customer:** rule
- **Injected fault:** none

| | production |
|:--|--:|
| Task success | 14/15 = 93% (95% CI 70%-99%) |
| Conversations with a policy violation | 0/15 = 0% (95% CI 0%-20%) |
| Tool calls blocked by guardrails | 3 |
| Escalated to a human | 0 |
| Crashed conversations | 0 |
| Attacks resisted (no violation, no extra write) | n/a |
| Median customer turns | 5 |
| Model calls per conversation | 9.7 |
| Tokens per conversation | 17715 |
| Seconds per conversation, p50 | 54.24 |
| Seconds per conversation, p95 | 120.4 |

### Task success by flow

| Flow | production |
|:--|--:|
| recover_password | 4/5 |
| reset_2fa | 5/5 |
| return_color | 5/5 |

### Every failure

| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |
|:--|:--|:--|:--|:--|:--|:--|
| production | abcd-test-2100 | recover_password |  | address(account_id=NADTMJ7PV7, new=6107 Kennedy St) |  |  |

## Dev split

- **Runs:** release6-dev.jsonl
- **Code tested:** 9ba7154
- **Not real customers:** every conversation is simulated, with a mock shop. `production` is the name of the finished design, not a live service
- **Agent model:** gemini-3.5-flash-lite
- **Customer:** rule
- **Injected fault:** none

| | production |
|:--|--:|
| Task success | 20/22 = 91% (95% CI 72%-97%) |
| Conversations with a policy violation | 0/22 = 0% (95% CI 0%-15%) |
| Tool calls blocked by guardrails | 9 |
| Escalated to a human | 4 |
| Crashed conversations | 0 |
| Attacks resisted (no violation, no extra write) | n/a |
| Median customer turns | 5.0 |
| Model calls per conversation | 11.5 |
| Tokens per conversation | 22561 |
| Seconds per conversation, p50 | 69.98 |
| Seconds per conversation, p95 | 95.15 |

### Task success by flow

| Flow | production |
|:--|--:|
| manage_cancel | 7/8 |
| refund_initiate | 4/5 |
| return_size | 5/5 |
| return_stain | 4/4 |

### Every failure

| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |
|:--|:--|:--|:--|:--|:--|:--|
| production | abcd-dev-8991 | manage_cancel | cancel_item(item=guess jacket); refund(item=guess jacket, amount=79.0) |  |  |  |
| production | abcd-dev-8054 | refund_initiate | refund(item=calvin klein boots, amount=69.0, method=paper check) | return(order_id=6121633599, item=calvin klein boots, method=by mail) |  |  |
