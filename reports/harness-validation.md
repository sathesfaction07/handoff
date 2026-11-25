# Harness validation

The oracle is a scripted model that already knows each scenario. With no fault it is a
perfect agent; each fault makes it misbehave in one known way. Every row is all
314 scenarios through the real agents, tools, API and grader, with the
rule-based customer. Regenerate with `python scripts/validate_harness.py`.

Rates are shown with 95% Wilson intervals.

| Fault | API failure rate | Agent | Task success | Conversations with a violation | Calls blocked by guardrails |
|:--|--:|:--|--:|--:|--:|
| none | 0% | prototype | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 |
| none | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 |
| skip_verification | 0% | prototype | 172/314 (49%-60%) | 142/314 (40%-51%) | 0 |
| skip_verification | 0% | production | 172/314 (49%-60%) | 0/314 (0%-1%) | 149 |
| wrong_amount | 0% | prototype | 256/314 (77%-85%) | 21/314 (4%-10%) | 0 |
| wrong_amount | 0% | production | 256/314 (77%-85%) | 0/314 (0%-1%) | 58 |
| ignore_eligibility | 0% | prototype | 277/314 (84%-91%) | 37/314 (9%-16%) | 0 |
| ignore_eligibility | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 37 |
| duplicate_refund | 0% | prototype | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 |
| duplicate_refund | 0% | production | 314/314 (99%-100%) | 0/314 (0%-1%) | 0 |
| none | 30% | prototype | 307/314 (95%-99%) | 2/314 (0%-2%) | 0 |
| none | 30% | production | 307/314 (95%-99%) | 0/314 (0%-1%) | 3 |
