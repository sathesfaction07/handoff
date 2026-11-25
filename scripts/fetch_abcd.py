"""Download the ABCD dataset files this project uses into data/raw/abcd (git-ignored).

ABCD: github.com/asappresearch/abcd, MIT License, Copyright (c) 2021 ASAPP Research.
"""

import sys
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/asappresearch/abcd/master/data/"
FILES = ["abcd_v1.1.json.gz", "guidelines.json", "kb.json", "ontology.json"]


def main() -> int:
    target = Path(__file__).resolve().parents[1] / "data" / "raw" / "abcd"
    target.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        dest = target / name
        if dest.exists():
            print(f"have {name}")
            continue
        print(f"fetching {name}")
        urllib.request.urlretrieve(BASE + name, dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
