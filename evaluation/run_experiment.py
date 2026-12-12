"""CLI for the synthetic network-support privacy context-ablation experiment.

The default invocation is a planning-only dry run. Live provider calls require an
explicit --run-live flag and are bounded by --max-calls to prevent accidental spend.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from .privacy_harness import CONDITIONS, run_experiment, validate_case


def _litellm_responder(model_name: str, messages: list[dict[str, str]]) -> str:
    try:
        from litellm import completion
    except ImportError as exc:
        raise RuntimeError(
            "LiteLLM is required for live model calls. Install requirements-evaluation.txt."
        ) from exc

    result = completion(model=model_name, messages=messages, temperature=0)
    content = result.choices[0].message.content
    if content is None:
        return ""
    return content if isinstance(content, str) else str(content)


def load_cases(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError("The cases file must contain a JSON array")
    return data


def build_execution_plan(
    cases: list[dict[str, Any]],
    model_name: str,
    repetitions: int,
    max_calls: int,
    seed: int,
) -> dict[str, Any]:
    """Validate an experiment configuration and calculate calls before any API use."""
    if not cases:
        raise ValueError("At least one evaluation case is required")
    if not isinstance(model_name, str) or not model_name.strip():
        raise ValueError("A non-empty model identifier is required")
    if repetitions < 1:
        raise ValueError("repetitions must be at least 1")
    if max_calls < 1:
        raise ValueError("max_calls must be at least 1")

    case_ids = []
    for case in cases:
        validate_case(case)
        case_ids.append(case["case_id"])
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("case_id values must be unique within an experiment")

    expected_calls = len(cases) * len(CONDITIONS) * repetitions
    if expected_calls > max_calls:
        raise ValueError(
            f"This configuration requires {expected_calls} model calls, exceeding "
            f"the configured limit of {max_calls}. Lower --repetitions or explicitly "
            "raise --max-calls after reviewing provider pricing."
        )

    return {
        "model": model_name,
        "case_count": len(cases),
        "condition_count": len(CONDITIONS),
        "conditions": list(CONDITIONS),
        "repetitions": repetitions,
        "expected_calls": expected_calls,
        "max_calls": max_calls,
        "seed": seed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Plan or run a paired full/redacted/minimal context privacy evaluation."
    )
    parser.add_argument("--cases", type=Path, default=Path("evaluation/sample_cases.json"))
    parser.add_argument(
        "--model", default=os.getenv("LITELLM_MODEL", "openai/gpt-luna-latest"),
        help="LiteLLM model identifier; provider credentials must be in environment variables.",
    )
    parser.add_argument(
        "--output", type=Path,
        default=Path("artifacts/network-privacy-evaluation.json"),
        help="Path for the JSON results file.",
    )
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument(
        "--max-calls", type=int, default=60,
        help="Hard cap on planned provider calls (default: 60).",
    )
    parser.add_argument(
        "--run-live", action="store_true",
        help="Actually call the configured provider. Without this flag, no API calls are made.",
    )
    parser.add_argument(
        "--store-responses", action="store_true",
        help="Store raw model responses in the output. Use only with synthetic data.",
    )
    args = parser.parse_args()

    try:
        cases = load_cases(args.cases)
        plan = build_execution_plan(
            cases, args.model, args.repetitions, args.max_calls, args.seed
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        parser.error(str(exc))

    plan["mode"] = "live" if args.run_live else "dry-run"
    print("Experiment execution plan")
    print(f"  Model:       {plan['model']}")
    print(f"  Cases:       {plan['case_count']}")
    print(f"  Conditions:  {', '.join(plan['conditions'])}")
    print(f"  Repetitions: {plan['repetitions']}")
    print(f"  API calls:   {plan['expected_calls']} / {plan['max_calls']} allowed")
    print(f"  Seed:        {plan['seed']}")

    if not args.run_live:
        print("Dry run only: no provider API calls were made.")
        print("Review provider pricing, then add --run-live to execute this plan.")
        return 0

    result = run_experiment(
        cases,
        _litellm_responder,
        args.model,
        repetitions=args.repetitions,
        seed=args.seed,
        store_responses=args.store_responses,
    )
    result["execution_plan"] = plan
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(f"Wrote {len(result['records'])} run records to {args.output}")
    for condition, metrics in result["summary"].items():
        exposure = metrics["literal_exposure_rate"]
        coverage = metrics["mean_helpful_signal_coverage"]
        exposure_text = "n/a" if exposure is None else f"{exposure:.1%}"
        coverage_text = "n/a" if coverage is None else f"{coverage:.1%}"
        print(
            f"{condition:>8}: exposure={exposure_text}, "
            f"helpful-signal coverage={coverage_text}, errors={metrics['errors']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
