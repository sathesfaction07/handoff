"""Rebuild data/scenarios.jsonl from the raw ABCD file (run scripts/fetch_abcd.py first)."""

import sys
from collections import Counter
from pathlib import Path

from handoff.evals import scenarios

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    built = scenarios.build(ROOT / "data" / "raw" / "abcd" / "abcd_v1.1.json.gz")
    scenarios.save(built, ROOT / "data" / "scenarios.jsonl")
    for subflow, n in sorted(Counter(s.subflow for s in built).items()):
        print(f"{subflow:24} {n}")
    print(f"{'total':24} {len(built)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
