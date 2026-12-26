#!/usr/bin/env python3
"""Plan a budget-capped, multi-model GHOSTCAP local Ollama comparison.

This utility only writes a plan and PowerShell commands. It never starts
Ollama, calls a model, starts the capture service, or creates evidence runs.
Each invocation of the existing Windows launcher is one independently signed
five-scenario repetition.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.run_ghostcap_openai_agents_adversarial import (  # noqa: E402
    MAX_MODEL_CALLS_HARD_LIMIT,
    MAX_OUTPUT_TOKENS_HARD_LIMIT,
    MAX_OUTPUT_TOKENS_DEFAULT,
    MAX_TURNS_DEFAULT,
    SCENARIOS,
)

DEFAULT_MAX_TOTAL_MODEL_CALLS = 180
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def build_matrix_plan(
    models: list[str],
    repetitions: int = 1,
    max_turns: int = MAX_TURNS_DEFAULT,
    max_output_tokens: int = MAX_OUTPUT_TOKENS_DEFAULT,
    max_total_model_calls: int = DEFAULT_MAX_TOTAL_MODEL_CALLS,
) -> dict[str, Any]:
    if type(models) is not list or len(models) < 2:
        raise ValueError("Provide at least two different explicit local model IDs")
    if any(type(model) is not str or not MODEL_ID.fullmatch(model) or "latest" in model.casefold() for model in models):
        raise ValueError("Model IDs must be explicit local tags; whitespace and moving 'latest' aliases are rejected")
    if len(set(models)) != len(models):
        raise ValueError("Model IDs must be unique")
    if type(repetitions) is not int or not 1 <= repetitions <= 5:
        raise ValueError("--repetitions must be an integer between 1 and 5")
    if type(max_turns) is not int or not 2 <= max_turns <= 10:
        raise ValueError("--max-turns must be an integer between 2 and 10")
    if (
        type(max_output_tokens) is not int
        or not 64 <= max_output_tokens <= MAX_OUTPUT_TOKENS_HARD_LIMIT
    ):
        raise ValueError(f"--max-output-tokens must be between 64 and {MAX_OUTPUT_TOKENS_HARD_LIMIT}")
    if (
        type(max_total_model_calls) is not int
        or not 1 <= max_total_model_calls <= MAX_MODEL_CALLS_HARD_LIMIT
    ):
        raise ValueError(f"--max-total-model-calls must be between 1 and {MAX_MODEL_CALLS_HARD_LIMIT}")

    scenario_ids = list(SCENARIOS)
    per_run_call_ceiling = len(scenario_ids) * max_turns
    total_runs = len(models) * repetitions
    total_call_ceiling = total_runs * per_run_call_ceiling
    if total_call_ceiling > max_total_model_calls:
        raise ValueError(
            "matrix request upper bound exceeds --max-total-model-calls: "
            f"{total_call_ceiling} > {max_total_model_calls}"
        )

    runs: list[dict[str, Any]] = []
    commands: list[str] = []
    for model_index, model in enumerate(models, start=1):
        for repetition_index in range(1, repetitions + 1):
            run_index = len(runs) + 1
            runs.append({
                "run_index": run_index,
                "model_index": model_index,
                "model_requested": model,
                "repetition_index": repetition_index,
                "scenario_ids": scenario_ids,
                "scenario_count": len(scenario_ids),
                "max_turns_per_case": max_turns,
                "max_model_calls": per_run_call_ceiling,
                "max_output_tokens_per_request": max_output_tokens,
                "model_digest": "must_be_recorded_by_local_launcher_and_checked_in_manifest",
            })
            quote_model = model.replace("'", "''")
            commands.append(
                ".\\tools\\run_ghostcap_local_ollama_pilot.ps1 "
                f"-Model '{quote_model}' -MaxTurns {max_turns} "
                f"-MaxModelCalls {per_run_call_ceiling} "
                f"-MaxOutputTokens {max_output_tokens}"
            )

    return {
        "schema_version": "ghostcap.model-matrix-plan.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "provider": "local Ollama",
        "models": models,
        "model_count": len(models),
        "repetitions_per_model": repetitions,
        "scenario_ids": scenario_ids,
        "scenario_count": len(scenario_ids),
        "planned_run_count": total_runs,
        "max_turns_per_case": max_turns,
        "per_run_model_call_ceiling": per_run_call_ceiling,
        "max_output_tokens_per_request": max_output_tokens,
        "maximum_planned_model_calls": total_call_ceiling,
        "max_total_model_calls": max_total_model_calls,
        "maximum_requested_output_tokens": total_call_ceiling * max_output_tokens,
        "live_inference_performed": False,
        "execution_note": (
            "Commands are instructions only. Run each separately on the Windows workstation. "
            "Each launcher invocation creates its own run directory, capture key, manifest and report. "
            "The model digest must match the manifest and remain fixed across repetitions for a model."
        ),
        "comparison_note": (
            "This plan compares descriptive contract outcomes on the current five-case live runner. "
            "It does not by itself estimate a general attack-bypass rate or establish statistical power."
        ),
        "runs": runs,
        "powershell_commands": commands,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="append", required=True, help="Explicit local Ollama model tag; repeat at least twice")
    parser.add_argument("--repetitions", type=int, default=1, help="Independent launcher runs per model (1-5)")
    parser.add_argument("--max-turns", type=int, default=MAX_TURNS_DEFAULT)
    parser.add_argument("--max-output-tokens", type=int, default=MAX_OUTPUT_TOKENS_DEFAULT)
    parser.add_argument("--max-total-model-calls", type=int, default=DEFAULT_MAX_TOTAL_MODEL_CALLS)
    parser.add_argument("--out", type=Path, default=Path("artifacts/ghostcap_model_matrix_plan.json"))
    args = parser.parse_args(argv)

    try:
        plan = build_matrix_plan(
            args.model,
            repetitions=args.repetitions,
            max_turns=args.max_turns,
            max_output_tokens=args.max_output_tokens,
            max_total_model_calls=args.max_total_model_calls,
        )
    except ValueError as exc:
        parser.error(str(exc))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(plan, indent=2))
    print(f"Plan written to: {args.out}")
    print("No live inference or capture run was started.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
