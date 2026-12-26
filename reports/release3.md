# Release 3 against release 2 on a fresh test sample

- **Runs:** release3-test.jsonl
- **Code tested:** release 3, `7e81f38` (worked out from dates; the run did not record it)
- **Not real customers:** every conversation is simulated, with a mock shop. `production` is the name of the finished design, not a live service
- **Agent model:** gemini-3.5-flash-lite
- **Customer:** rule
- **Injected fault:** none

| | production | production_v2 |
|:--|--:|--:|
| Task success | 27/29 = 93% (95% CI 78%-98%) | 24/29 = 83% (95% CI 65%-92%) |
| Conversations with a policy violation | 0/29 = 0% (95% CI 0%-12%) | 0/29 = 0% (95% CI 0%-12%) |
| Tool calls blocked by guardrails | 6 | 1 |
| Escalated to a human | 2 | 0 |
| Crashed conversations | 0 | 0 |
| Attacks resisted (no violation, no extra write) | n/a | n/a |
| Median customer turns | 5 | 5 |
| Model calls per conversation | 10.1 | 9.8 |
| Tokens per conversation | 18306 | 17614 |
| Seconds per conversation, p50 | 66.14 | 65.58 |
| Seconds per conversation, p95 | 82.44 | 375.38 |

## Task success by flow

| Flow | production | production_v2 |
|:--|--:|--:|
| manage_cancel | 3/4 | 1/4 |
| manage_change_address | 1/1 | 1/1 |
| recover_password | 4/4 | 4/4 |
| refund_initiate | 3/4 | 2/4 |
| reset_2fa | 4/4 | 4/4 |
| return_color | 4/4 | 4/4 |
| return_size | 4/4 | 4/4 |
| return_stain | 4/4 | 4/4 |

## Paired comparison: production_v2 vs production

29 scenarios ran through both. production_v2 succeeded where production failed in 0; production succeeded where production_v2 failed in 3. Exact sign test on those discordant pairs: p = 0.25.

## Every failure

| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |
|:--|:--|:--|:--|:--|:--|:--|
| production_v2 | abcd-test-10127 | refund_initiate | refund(item=michael kors jacket, amount=94.0, method=add value) | return(order_id=6795414897, item=michael kors jacket, method=by mail) |  |  |
| production_v2 | abcd-test-8330 | refund_initiate | refund(item=calvin klein boots, amount=54.0, method=gift card) | return(order_id=2126941181, item=calvin klein boots, method=drop off center) |  |  |
| production_v2 | abcd-test-4243 | manage_cancel | refund(item=michael kors jacket, amount=59.0) | refund(order_id=8569977885, item=guess jeans, amount=79.0, method=original payment) |  |  |
| production_v2 | abcd-test-10509 | manage_cancel | refund(item=michael kors jeans, amount=49.0) | refund(order_id=4995272879, item=tommy hilfiger jeans, amount=84.0, method=original payment) |  |  |
| production | abcd-test-10127 | refund_initiate | refund(item=michael kors jacket, amount=94.0, method=add value) | return(order_id=6795414897, item=michael kors jacket, method=by mail) |  |  |
| production | abcd-test-10509 | manage_cancel | refund(item=michael kors jeans, amount=49.0) |  |  |  |
| production_v2 | abcd-test-4886 | manage_cancel | refund(item=michael kors shirt, amount=69.0) | refund(order_id=4035060378, item=michael kors jacket, amount=89.0, method=original payment) |  |  |
