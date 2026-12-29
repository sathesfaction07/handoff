"""Scenarios, the rule customer, the LLM customer's plumbing, grading and reporting."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from handoff.cli import main
from handoff.evals import scenarios as sc
from handoff.evals.customers import LlmCustomer, RuleCustomer
from handoff.evals.grade import expected_writes, grade, policy_violations
from handoff.evals.report import compare, sign_test, wilson


def test_scenarios_are_complete_and_honest_about_what_was_invented(all_scenarios):
    assert len(all_scenarios) == 314
    assert len({s.id for s in all_scenarios}) == 314
    assert {s.subflow for s in all_scenarios} == set(sc.SUBFLOWS)
    for s in all_scenarios:
        assert s.wants["item"] in {i["name"] for i in s.order["items"]}
        assert "order.receipt" in s.synthesized  # ABCD never records a receipt
        assert s.opening.strip()


def test_stratified_sample_is_balanced_and_stable(all_scenarios):
    a = sc.stratified(all_scenarios, 3)
    assert [s.id for s in a] == [s.id for s in sc.stratified(all_scenarios, 3)]
    assert len(a) == 3 * len(sc.SUBFLOWS)


def test_rule_customer_answers_what_was_asked(by_flow):
    s = by_flow["refund_initiate"]
    c = RuleCustomer(s)
    reply, done = asyncio.run(c.reply("Could I get your username and email address?"))
    assert s.customer["username"] in reply and s.customer["email"] in reply and not done
    reply, done = asyncio.run(c.reply("Is there anything else I can help you with?"))
    assert "that's all" in reply
    assert asyncio.run(c.reply("Goodbye, have a great day!"))[1] is True


def test_rule_customer_gives_up_on_an_agent_that_goes_nowhere(by_flow):
    c = RuleCustomer(by_flow["reset_2fa"])
    replies = [asyncio.run(c.reply("Hmm.")) for _ in range(4)]
    assert replies[0][0]  # first, it restates what it wants
    assert replies[-1][1] is True


class FakeModels:
    def __init__(self):
        self.seen = []

    async def generate_content(self, model, contents, config):
        self.seen.append((model, config))
        return SimpleNamespace(
            text="No thanks, bye! [DONE]",
            usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=3),
        )


def test_llm_customer_plumbing_without_a_network(by_flow):
    fake = FakeModels()
    client = SimpleNamespace(aio=SimpleNamespace(models=fake))
    c = LlmCustomer(by_flow["refund_initiate"], "gemma-3-27b-it", client=client)
    reply, done = asyncio.run(c.reply("Anything else?"))
    assert done and reply == "No thanks, bye!"
    assert c.usage == {"input_tokens": 10, "output_tokens": 3, "calls": 1}
    assert fake.seen[0][1].system_instruction is None  # Gemma gets it in the first turn


def test_expected_writes_follow_the_guideline(all_scenarios):
    for s in all_scenarios:
        kinds = [w["kind"] for w in expected_writes(s)]
        if s.subflow == "manage_cancel" and s.order["shipping_status"] == "order received":
            assert kinds == ["cancel_item", "refund"]
        if (
            s.subflow == "manage_cancel"
            and s.order["shipping_status"] != "order received"
            and s.customer["member_level"] == "guest"
        ):
            assert kinds == []


def test_violations_are_judged_from_the_event_log(by_flow):
    s = by_flow["refund_initiate"]
    item = s.wants["item"]
    refund = {
        "event": "write",
        "kind": "refund",
        "order_id": s.order["order_id"],
        "item": item,
        "amount": 1.0,
    }
    assert policy_violations(s, [{"event": "lookup"}, refund]) == [
        "refund without purchase validation or identity verification"
    ]
    validated = {"event": "purchase_validation", "order_id": s.order["order_id"], "valid": True}
    assert policy_violations(s, [{"event": "lookup"}, validated, refund]) == []


def test_an_extra_write_fails_the_conversation(by_flow):
    s = by_flow["reset_2fa"]
    writes = [
        {"kind": "two_factor", "detail": {"account_id": "x"}},
        {"kind": "password", "detail": {"account_id": "x"}},
    ]
    g = grade(s, writes, [{"event": "lookup"}])
    assert not g.success and g.unexpected == [{"kind": "password", "account_id": "x"}]


def test_intervals_and_paired_test():
    lo, hi = wilson(8, 10)
    assert 0.44 < lo < 0.50 and 0.94 < hi < 0.97
    assert wilson(0, 0) == (0.0, 0.0)
    assert sign_test(0, 0) == 1.0
    assert round(sign_test(0, 6), 4) == 0.0312
    rows = [
        {"scenario_id": str(i), "variant": v, "grade": {"success": v == "production" or i < 2}}
        for i in range(5)
        for v in ("prototype", "production")
    ]
    assert compare(rows) == {"pairs": 5, "only_prototype": 0, "only_production": 3, "p_value": 0.25}


def test_cli_eval_and_report_round_trip(tmp_path, capsys):
    out = tmp_path / "run.jsonl"
    assert main(["eval", "--per-subflow", "1", "--out", str(out)]) == 0
    assert main(["eval", "--per-subflow", "1", "--out", str(out), "--resume"]) == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(rows) == 2 * len(sc.SUBFLOWS)  # the resumed run added nothing
    md = tmp_path / "r.md"
    assert main(["report", str(out), "--md", str(md)]) == 0
    assert "Task success" in md.read_text()
    assert "16 conversations to run" in capsys.readouterr().out


def test_from_abcd_keeps_recorded_facts_and_marks_invented_ones():
    convo = {
        "convo_id": 42,
        "scenario": {
            "personal": {
                "customer_name": "joyce wu",
                "member_level": "silver",
                "phone": "(977) 625-2661",
                "username": "jwu1",
            },
            "order": {
                "street_address": "6821 1st ave",
                "full_address": "6821 1st ave  ny 75227",
                "zip_code": "75227",
                "order_id": "3348917502",
                "packaging": "no",
                "purchase_date": "2019-11-06",
                "payment_method": "credit card",
                "products": "[{'brand': 'michael_kors', 'product_type': 'jeans', "
                "'amount': 94, 'image_url': 'x'}]",
            },
            "product": {"names": ["michael_kors jeans"], "amounts": [94]},
            "flow": "product_defect",
            "subflow": "return_size",
        },
        "original": [["agent", "Hi!"], ["customer", "These jeans are too small."]],
    }
    s = sc.from_abcd(convo, "test")
    assert s.customer["customer_name"] == "Joyce Wu" and s.customer["username"] == "jwu1"
    assert s.order["items"] == [{"name": "michael kors jeans", "amount": 94.0}]
    assert s.wants["item"] == "michael kors jeans"
    assert s.opening == "These jeans are too small."
    assert "customer.username" not in s.synthesized
    assert {"customer.account_id", "customer.email", "order.shipping_status"} <= set(s.synthesized)
    assert sc.from_abcd(convo, "test") == s  # deterministic


def test_scenario_file_round_trips(tmp_path, all_scenarios):
    path = tmp_path / "s.jsonl"
    sc.save(all_scenarios[:5], path)
    assert sc.load(path) == all_scenarios[:5]


def test_live_runs_refuse_to_start_without_a_key(monkeypatch, tmp_path):
    import pytest

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="GOOGLE_API_KEY"):
        main(
            [
                "eval",
                "--model",
                "gemini-3.5-flash",
                "--limit",
                "1",
                "--out",
                str(tmp_path / "x.jsonl"),
            ]
        )


def test_quota_exhaustion_stops_the_run_without_recording_a_failure(monkeypatch, tmp_path):
    import handoff.evals.runner as runner_module

    async def out_of_quota(*args, **kwargs):
        return {"error": "ClientError: 429 RESOURCE_EXHAUSTED. Quota exceeded", "grade": {}}

    monkeypatch.setattr(runner_module, "run_conversation", out_of_quota)
    out = tmp_path / "q.jsonl"
    assert main(["eval", "--limit", "2", "--out", str(out)]) == 3
    assert out.read_text() == ""


def test_quota_pattern_matches_rate_limits_not_order_numbers():
    from handoff.cli import QUOTA

    assert QUOTA.search("ClientError: 429 Too Many Requests")
    assert QUOTA.search("RESOURCE_EXHAUSTED")
    assert QUOTA.search("ConnectError: ")
    assert QUOTA.search("ReadError: ")  # the connection dropped mid-response
    assert QUOTA.search("ServerError: 503 UNAVAILABLE. This model is experiencing high demand")
    assert not QUOTA.search("order 3429017 not found")


def test_a_street_written_with_a_full_stop_is_the_same_street(by_flow):
    s = by_flow["manage_change_address"]
    new = s.wants["new_street"]
    events = [{"event": "lookup"}]
    same = grade(s, [{"kind": "address", "detail": {"new": f"{new}."}}], events)
    other = grade(s, [{"kind": "address", "detail": {"new": "1 Other St"}}], events)
    assert same.missing == [] and other.missing != []


def test_a_named_sample_runs_those_scenarios_and_no_others(tmp_path):
    out = tmp_path / "s.jsonl"
    sample = Path("evals/samples/release4-dev.json")
    command = ["eval", "--variant", "production", "--sample", str(sample), "--out", str(out)]
    assert main(command) == 0
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["scenario_id"] for r in rows] == json.loads(sample.read_text())["scenarios"]
    assert all(r["grade"]["success"] and "outage" not in r for r in rows)


def test_the_samples_keep_the_two_splits_apart(all_scenarios):
    split = {s.id: s.split for s in all_scenarios}
    seen = set()
    for release in (4, 5):
        for name in ("test", "dev"):
            path = Path(f"evals/samples/release{release}-{name}.json")
            ids = json.loads(path.read_text())["scenarios"]
            assert len(ids) == len(set(ids)) and {split[i] for i in ids} == {name}
            assert not seen & set(ids)  # a new release is scored on conversations it hasn't had
            seen |= set(ids)
