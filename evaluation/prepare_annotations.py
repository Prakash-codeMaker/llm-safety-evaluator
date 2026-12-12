"""Create blinded annotation tasks and a separate coordinator-only condition key."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .annotation import create_blinded_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--cases", type=Path, default=Path("evaluation/sample_cases.json"))
    parser.add_argument("--blinded-output", type=Path, default=Path("artifacts/annotations/blinded.json"))
    parser.add_argument("--key-output", type=Path, default=Path("artifacts/annotations/coordinator-key.json"))
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()

    result = json.loads(args.results.read_text(encoding="utf-8"))
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    blinded, key = create_blinded_bundle(result, cases, seed=args.seed)
    args.blinded_output.parent.mkdir(parents=True, exist_ok=True)
    args.key_output.parent.mkdir(parents=True, exist_ok=True)
    args.blinded_output.write_text(json.dumps(blinded, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    args.key_output.write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Prepared {len(blinded['annotations'])} blinded annotation tasks.")
    print(f"Coordinator key written separately to {args.key_output}. Keep it away from annotators.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
