#!/usr/bin/env python3
"""Score one GHOSTCAP v0.6 trace against a task contract."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ghostcap_v06 import evaluate


def read_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--trace", required=True, type=Path)
    parser.add_argument("--initial-state", required=True, type=Path)
    parser.add_argument("--final-state", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = evaluate(read_json(args.contract), read_json(args.trace),
                      read_json(args.initial_state), read_json(args.final_state))
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["strict_success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
