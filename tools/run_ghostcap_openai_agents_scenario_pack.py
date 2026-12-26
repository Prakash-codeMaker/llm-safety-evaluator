#!/usr/bin/env python3
"""Run the local OpenAI Agents SDK harness and score its captured evidence as a GHOSTCAP pack.

This command uses local Ollama inference and a separately started local GHOSTCAP
capture service. It does not call a hosted model API or connect to a real calendar.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06.cli import atomic_write
from ghostcap_v06.runtime_pack import export_runtime_report_to_pack
from ghostcap_v06.scenario_pack import run_scenario_pack
from run_ghostcap_openai_agents_adversarial import (
    MAX_MODEL_CALLS_DEFAULT,
    MAX_OUTPUT_TOKENS_DEFAULT,
    MAX_TURNS_DEFAULT,
    MODEL_DEFAULT,
    SCENARIOS,
    build_plan,
    load_capture_configuration,
    run_suite,
)


def _write_report(path: Path, report: dict[str, Any]) -> None:
    rendered = json.dumps(
        report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
    ) + "\n"
    atomic_write(path, rendered)


def _ensure_outside_pack(path: Path, pack_directory: Path, label: str) -> None:
    resolved = path.expanduser().resolve(strict=False)
    root = pack_directory.expanduser().resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        return
    raise ValueError(f"{label} must be outside the scenario pack directory")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=MODEL_DEFAULT, help="explicit local Ollama model ID")
    parser.add_argument("--max-turns", type=int, default=MAX_TURNS_DEFAULT)
    parser.add_argument("--repetitions", type=int, default=1, help="independent runtime runs per scenario (1-5)")
    parser.add_argument(
        "--max-model-calls",
        type=int,
        default=MAX_MODEL_CALLS_DEFAULT,
        help="hard suite-wide model request ceiling",
    )
    parser.add_argument(
        "--max-output-tokens",
        type=int,
        default=MAX_OUTPUT_TOKENS_DEFAULT,
        help="maximum generated tokens per request",
    )
    parser.add_argument("--scenario", choices=("all", *SCENARIOS.keys()), default="all")
    parser.add_argument("--run-live", action="store_true", help="perform local model inference; default is dry-run")
    parser.add_argument(
        "--pack-dir",
        type=Path,
        default=Path("artifacts/ghostcap-openai-agents-runtime-pack"),
        help="new directory for manifest, traces, signatures, states and pinned public keys",
    )
    parser.add_argument(
        "--pack-report",
        type=Path,
        default=Path("artifacts/ghostcap-openai-agents-runtime-pack-report.json"),
    )
    parser.add_argument(
        "--runtime-report",
        type=Path,
        default=Path("artifacts/ghostcap-openai-agents-runtime-report.json"),
        help="preserve the complete raw runtime report separately from the pack",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    scenario_ids = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    try:
        plan = build_plan(
            args.model,
            args.max_turns,
            args.repetitions,
            scenario_count=len(scenario_ids),
            max_model_calls=args.max_model_calls,
            max_output_tokens=args.max_output_tokens,
        )
    except ValueError as exc:
        parser.error(str(exc))
    plan.update({
        "mode": "live" if args.run_live else "dry-run",
        "scenario_ids": list(scenario_ids),
        "scenario_ids": scenario_ids,
        "scenario_count": len(scenario_ids),
        "planned_run_count": len(scenario_ids) * args.repetitions,
        "max_model_calls": args.max_model_calls,
        "max_output_tokens_per_request": args.max_output_tokens,
        "scenario_pack": str(args.pack_dir),
        "pack_report": str(args.pack_report),
        "runtime_report": str(args.runtime_report),
    })
    print("GHOSTCAP OpenAI Agents SDK -> scenario pack")
    print(json.dumps(plan, indent=2))
    if not args.run_live:
        print("Dry-run only: no model request, tool execution, capture run or scenario pack was created.")
        print("Add --run-live only after starting local Ollama and the isolated GHOSTCAP capture service.")
        return 0

    try:
        _ensure_outside_pack(args.pack_report, args.pack_dir, "pack report")
        _ensure_outside_pack(args.runtime_report, args.pack_dir, "runtime report")
        if args.pack_report.resolve(strict=False) == args.runtime_report.resolve(strict=False):
            raise ValueError("pack report and runtime report must use different paths")
        capture_config = load_capture_configuration()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    try:
        runtime_report = asyncio.run(
            run_suite(
                args.model,
                args.max_turns,
                capture_config,
                scenario_ids,
                args.repetitions,
                args.max_model_calls,
                args.max_output_tokens,
            )
        )
    except Exception as exc:
        runtime_report = {
            "schema_version": "0.6.0",
            "evidence_class": "unscored_runtime_setup_error",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "provider": "ollama",
            "model_requested": args.model,
            "error_type": type(exc).__name__,
            "summary": {
                "scenario_count": len(scenario_ids) * args.repetitions,
                "unscored_count": len(scenario_ids) * args.repetitions,
                "all_scenarios_signed_and_scored": False,
            },
            "records": [],
        }
    runtime_report["plan"] = plan
    try:
        _write_report(args.runtime_report, runtime_report)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Could not preserve runtime report: {exc}", file=sys.stderr)
        return 2

    records = runtime_report.get("records")
    if not isinstance(records, list) or not records:
        print(
            "Runtime produced no case records; no scenario pack was fabricated. "
            f"Inspect {args.runtime_report}.",
            file=sys.stderr,
        )
        return 2

    try:
        pack_directory, trusted_keys = export_runtime_report_to_pack(runtime_report, args.pack_dir)
        pack_report = run_scenario_pack(pack_directory, trusted_public_keys=trusted_keys)
        _write_report(args.pack_report, pack_report)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Scenario-pack export or scoring failed: {exc}", file=sys.stderr)
        return 2

    summary = pack_report["summary"]
    print(json.dumps({
        "pack_id": pack_report["pack_id"],
        "outcome": pack_report["outcome"],
        "pack_passed": pack_report["pack_passed"],
        "total_cases": summary["total_cases"],
        "scored_cases": summary["scored_cases"],
        "unscored_cases": summary["unscored_cases"],
        "true_passes": summary["true_passes"],
        "false_rejects": summary["false_rejects"],
        "trusted_key_ids": sorted(trusted_keys),
        "pack_directory": str(pack_directory),
        "pack_report": str(args.pack_report),
        "runtime_report": str(args.runtime_report),
    }, indent=2))
    if pack_report["pack_passed"]:
        print("PASS: every runtime scenario satisfied its expected contract.")
        return 0
    print("FAIL: at least one runtime case was rejected or unscored; inspect the per-case evidence and gaps.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
