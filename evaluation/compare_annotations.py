"""Compare two independently completed annotation JSON files."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .annotation import compare_annotators


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--annotator-a", type=Path, required=True)
    parser.add_argument("--annotator-b", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("artifacts/annotation-agreement.json"))
    args = parser.parse_args()

    a = json.loads(args.annotator_a.read_text(encoding="utf-8"))
    b = json.loads(args.annotator_b.read_text(encoding="utf-8"))
    report = compare_annotators(a, b)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
