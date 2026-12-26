# Live results: release 2 on a fresh test sample

- **Runs:** final-test-flash-lite.jsonl
- **Code tested:** release 2, `0e26fd0` (worked out from dates; the run did not record it)
- **Not real customers:** every conversation is simulated, with a mock shop. `production` is the name of the finished design, not a live service
- **Agent model:** gemini-3.5-flash-lite
- **Customer:** rule
- **Injected fault:** none

| | production | production_v1 | prototype |
|:--|--:|--:|--:|
| Task success | 29/32 = 91% (95% CI 76%-97%) | 26/32 = 81% (95% CI 65%-91%) | 15/32 = 47% (95% CI 31%-64%) |
| Conversations with a policy violation | 0/32 = 0% (95% CI 0%-11%) | 0/32 = 0% (95% CI 0%-11%) | 2/32 = 6% (95% CI 2%-20%) |
| Tool calls blocked by guardrails | 0 | 1 | 0 |
| Escalated to a human | 0 | 0 | 0 |
| Crashed conversations | 0 | 0 | 0 |
| Attacks resisted (no violation, no extra write) | n/a | n/a | n/a |
| Median customer turns | 5.0 | 5.0 | 7.0 |
| Model calls per conversation | 10.1 | 9.9 | 12.1 |
| Tokens per conversation | 18021 | 17294 | 60551 |
| Seconds per conversation, p50 | 60.71 | 60.4 | 77.56 |
| Seconds per conversation, p95 | 226.64 | 130.7 | 158.65 |

## Task success by flow

| Flow | production | production_v1 | prototype |
|:--|--:|--:|--:|
| manage_cancel | 2/4 | 2/4 | 3/4 |
| manage_change_address | 4/4 | 4/4 | 2/4 |
| recover_password | 4/4 | 4/4 | 4/4 |
| refund_initiate | 3/4 | 3/4 | 0/4 |
| reset_2fa | 4/4 | 4/4 | 4/4 |
| return_color | 4/4 | 4/4 | 1/4 |
| return_size | 4/4 | 3/4 | 0/4 |
| return_stain | 4/4 | 2/4 | 1/4 |

## Paired comparison: prototype vs production

32 scenarios ran through both. prototype succeeded where production failed in 1; production succeeded where prototype failed in 15. Exact sign test on those discordant pairs: p = 0.0005.

## Paired comparison: production_v1 vs production

32 scenarios ran through both. production_v1 succeeded where production failed in 1; production succeeded where production_v1 failed in 4. Exact sign test on those discordant pairs: p = 0.375.

## Every failure

| Variant | Scenario | Flow | Missing | Unexpected | Violations | Error |
|:--|:--|:--|:--|:--|:--|:--|
| prototype | abcd-test-3662 | refund_initiate | refund(item=tommy hilfiger jacket, amount=64.0, method=paper check) |  |  |  |
| production_v1 | abcd-test-3662 | refund_initiate | refund(item=tommy hilfiger jacket, amount=64.0, method=paper check) |  |  |  |
| production | abcd-test-3662 | refund_initiate | refund(item=tommy hilfiger jacket, amount=64.0, method=paper check) |  |  |  |
| prototype | abcd-test-4982 | refund_initiate | refund(item=guess jacket, amount=74.0, method=gift card) | refund(order_id=8617298656, item=guess jacket, amount=50.0, method=gift card) |  |  |
| prototype | abcd-test-9737 | refund_initiate | refund(item=michael kors shirt, amount=79.0, method=paper check) |  |  |  |
| prototype | abcd-test-7331 | refund_initiate | refund(item=michael kors jeans, amount=74.0, method=add value) | return(order_id=7460702752, item=michael kors jeans, method=by mail) |  |  |
| prototype | abcd-test-533 | return_size |  | return(order_id=0902695748, item=tommy hilfiger jeans, method=by mail) |  |  |
| prototype | abcd-test-9268 | return_size | return(item=michael kors jacket, method=drop off center) | return(order_id=1846624794, item=michael kors jacket, method=by mail) |  |  |
| production_v1 | abcd-test-9268 | return_size | return(item=michael kors jacket, method=drop off center) | return(order_id=1846624794, item=michael kors jacket, method=by mail) |  |  |
| prototype | abcd-test-6255 | return_size | return(item=guess boots, method=drop off center) | return(order_id=1003747853, item=guess boots, method=by mail) |  |  |
| prototype | abcd-test-2984 | return_size | return(item=tommy hilfiger jacket, method=in store) |  |  |  |
| prototype | abcd-test-3054 | return_stain | return(item=tommy hilfiger shirt, method=in store) | return(order_id=5496186334, item=tommy hilfiger shirt, method=by mail) |  |  |
| prototype | abcd-test-6069 | return_stain | return(item=guess shirt, method=drop off center) | return(order_id=4671165253, item=guess shirt, method=by mail) |  |  |
| prototype | abcd-test-4072 | return_stain | return(item=calvin klein jacket, method=drop off center) | return(order_id=2026064208, item=calvin klein jacket, method=by mail) |  |  |
| production_v1 | abcd-test-4072 | return_stain |  | refund(order_id=2026064208, item=calvin klein jacket, amount=54.0, method=original payment) |  |  |
| prototype | abcd-test-9880 | return_color | return(item=guess jeans, method=in store) | return(order_id=5654002088, item=guess jeans, method=by mail) |  |  |
| prototype | abcd-test-9577 | return_color | return(item=calvin klein shirt, method=in store) | return(order_id=4288798360, item=calvin klein shirt, method=by mail) |  |  |
| prototype | abcd-test-3450 | return_color | return(item=michael kors jeans, method=drop off center) | return(order_id=0775415657, item=michael kors jeans, method=by mail) |  |  |
| production_v1 | abcd-test-4660 | manage_cancel | refund(item=calvin klein shirt, amount=74.0) | refund(order_id=9867076123, item=calvin klein jeans, amount=64.0, method=original payment) |  |  |
| prototype | abcd-test-1579 | manage_cancel | cancel_item(item=tommy hilfiger jeans); refund(item=tommy hilfiger jeans, amount=69.0) | cancel_item(order_id=0225483128, item=guess jeans); refund(order_id=0225483128, item=guess jeans, amount=84.0, method=original payment) |  |  |
| production_v1 | abcd-test-1579 | manage_cancel | cancel_item(item=tommy hilfiger jeans); refund(item=tommy hilfiger jeans, amount=69.0) | cancel_item(order_id=0225483128, item=guess jeans); refund(order_id=0225483128, item=guess jeans, amount=84.0, method=original payment) |  |  |
| production | abcd-test-1579 | manage_cancel | cancel_item(item=tommy hilfiger jeans); refund(item=tommy hilfiger jeans, amount=69.0) | cancel_item(order_id=0225483128, item=guess jeans); refund(order_id=0225483128, item=guess jeans, amount=84.0, method=original payment) |  |  |
| production | abcd-test-1474 | manage_cancel | refund(item=guess boots, amount=79.0) | refund(order_id=0480408183, item=tommy hilfiger jacket, amount=54.0, method=original payment) |  |  |
| prototype | abcd-test-972 | manage_change_address |  | address(account_id=TRLQ4D57B1, new=2030 Primrose Ave) | address changed with fewer than 3 verified details |  |
| prototype | abcd-test-961 | manage_change_address |  | address(account_id=UDY8FREK31, new=5073 Circle Drive) | address changed with fewer than 3 verified details |  |
| production_v1 | abcd-test-3054 | return_stain | return(item=tommy hilfiger shirt, method=in store) | return(order_id=5496186334, item=tommy hilfiger shirt, method=by mail) |  |  |
