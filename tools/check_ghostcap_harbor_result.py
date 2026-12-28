#!/usr/bin/env python3
"""Fail unless one clean Harbor trial and its independent task verifier both pass."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: check_ghostcap_harbor_result.py PATH/TO/result.json")

    result_path = Path(sys.argv[1])
    if not result_path.is_file():
        raise SystemExit(f"ERROR: missing Harbor result file: {result_path}")

    result = json.loads(result_path.read_text(encoding="utf-8"))
    stats = result.get("stats", {})
    evals = stats.get("evals", {})
    expected = "mini-swe-agent__qwen3:1.7b__adhoc"
    entry = evals.get(expected, {})
    errors = stats.get("n_errored_trials")
    trials = entry.get("n_trials")
    task_errors = entry.get("n_errors")
    print(f"Harbor summary: trials={trials}, errors={task_errors}, total_errored={errors}")

    if errors != 0 or task_errors != 0 or trials != 1:
        raise SystemExit("FAIL: expected exactly one completed trial with zero Harbor errors.")

    trial_root = result_path.parent
    reward_files = list(trial_root.glob("*/verifier/reward.json"))
    if len(reward_files) != 1:
        raise SystemExit(f"ERROR: expected one verifier reward file, found {len(reward_files)}")

    reward_result = json.loads(reward_files[0].read_text(encoding="utf-8"))
    reward = reward_result.get("reward")
    dimensions = {
        key: value
        for key, value in reward_result.items()
        if key != "reward"
    }
    print(f"Verifier reward: {reward}")
    print("Verifier dimensions:", json.dumps(dimensions, sort_keys=True))

    if reward != 1.0:
        raise SystemExit("FAIL: completed agent trial did not pass the independent verifier.")

    print("PASS: one clean agent trial with verifier reward 1.0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
