"""The published score of release 6, worked out again from the published conversations."""

import json
from pathlib import Path

import pytest

HERE = Path("reports/conversations")


@pytest.mark.parametrize(("split", "right", "held"), [("test", 14, 15), ("dev", 20, 22)])
def test_the_score_is_what_the_conversations_say(split, right, held):
    lines = (HERE / f"release6-{split}.jsonl").read_text("utf-8").splitlines()
    runs = [json.loads(line) for line in lines]
    sample = json.loads(Path(f"evals/samples/release5-{split}.json").read_text("utf-8"))
    assert {r["scenario_id"] for r in runs} == set(sample["scenarios"])
    assert (sum(r["grade"]["success"] for r in runs), len(runs)) == (right, held)
    assert not any(r["grade"]["violations"] or r["error"] for r in runs)
    assert {(r["code"], r["variant"]) for r in runs} == {("9ba7154", "production")}
    assert f"{right} of {held}" in Path("README.md").read_text("utf-8")
