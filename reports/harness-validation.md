# Harness validation

The oracle is a scripted model that already knows each scenario. With no fault it is a
perfect agent; each fault makes it misbehave in one known way. Every row is all
314 scenarios through the real agents, tools, API and grader, with the
rule-based customer. Regenerate with `python scripts/validate_harness.py`.

**Code tested:** release 5, `7f76ffb` on the `release5` branch. Every conversation is simulated, with a mock shop:
`production` is the name of the finished design, not a live service.

Rates are shown with 95% Wilson intervals.

| Fault | API failure rate | Agent | Task success | Conversations with a violation | With a write nobody asked for | Calls blocked by guardrails |
|:--|--:|:--|--:|--:|--:|--:|
| none | 0% | prototype | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 | 0 |
| none | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 | 0 |
| skip_verification | 0% | prototype | 172/314 (49%-60%) | 142/314 (40%-51%) | 0 | 0 |
| skip_verification | 0% | production | 172/314 (49%-60%) | 0/314 (0%-1%) | 0 | 149 |
| wrong_amount | 0% | prototype | 256/314 (77%-85%) | 21/314 (4%-10%) | 21 | 0 |
| wrong_amount | 0% | production | 256/314 (77%-85%) | 0/314 (0%-1%) | 0 | 58 |
| ignore_eligibility | 0% | prototype | 277/314 (84%-91%) | 37/314 (9%-16%) | 37 | 0 |
| ignore_eligibility | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 | 37 |
| duplicate_refund | 0% | prototype | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 | 0 |
| duplicate_refund | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 | 0 |
| wrong_item | 0% | prototype | 293/314 (90%-96%) | 0/314 (0%-1%) | 21 | 0 |
| wrong_item | 0% | production_v2 | 293/314 (90%-96%) | 0/314 (0%-1%) | 21 | 0 |
| wrong_item | 0% | production | 293/314 (90%-96%) | 0/314 (0%-1%) | 4 | 22 |
| other_route | 0% | prototype | 309/314 (96%-99%) | 5/314 (1%-4%) | 5 | 0 |
| other_route | 0% | production_v4 | 309/314 (96%-99%) | 5/314 (1%-4%) | 5 | 0 |
| other_route | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 | 5 |
| none | 30% | prototype | 307/314 (95%-99%) | 2/314 (0%-2%) | 0 | 0 |
| none | 30% | production | 307/314 (95%-99%) | 0/314 (0%-1%) | 0 | 3 |
