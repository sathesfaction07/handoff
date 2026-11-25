import logging
from pathlib import Path

import pytest

from handoff.evals import scenarios as sc

ROOT = Path(__file__).resolve().parents[1]

logging.getLogger("google_adk").setLevel(logging.ERROR)
logging.getLogger("google.adk").setLevel(logging.ERROR)


@pytest.fixture(scope="session")
def all_scenarios() -> list[sc.Scenario]:
    return sc.load(ROOT / "data" / "scenarios.jsonl")


@pytest.fixture(scope="session")
def by_flow(all_scenarios: list[sc.Scenario]) -> dict[str, sc.Scenario]:
    first: dict[str, sc.Scenario] = {}
    for s in all_scenarios:
        first.setdefault(s.subflow, s)
    return first
