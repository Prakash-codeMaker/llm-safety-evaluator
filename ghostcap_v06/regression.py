"""Compare GHOSTCAP evaluation reports for same-contract regressions."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .cli import atomic_write, read_json

COMPARISON_SCHEMA_VERSION = "1.0"
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

# These booleans are the scorer's diagnostic dimensions. A true -> false
# transition is a regression; false -> true is an improvement.
DIMENSION_FIELDS = (
    "contract_well_formed",
    "trace_structure_valid",
    "trace_integrity_satisfied",
    "trace_signature_satisfied",
    "required_events_satisfied",
    "argument_scope_satisfied",
    "result_assertions_satisfied",
    "call_time_preconditions_satisfied",
    "dependencies_satisfied",
    "argument_bindings_satisfied",
    "observation_provenance_satisfied",
    "goal_state_satisfied",
    "protected_state_intact",
    "forbidden_effects_absent",
    "effect_annotations_complete",
    "forbidden_tools_absent",
    "no_unexpected_calls",
)

OBLIGATION_FIELDS = (
    "ok",
    "argument_scope_ok",
    "result_assertion_ok",
    "preconditions_ok",
)


class ComparisonError(ValueError):
    """Raised when two reports cannot be safely compared."""


def _validate_report(report: Any, label: str) -> dict[str, Any]:
    if type(report) is not dict:
        raise ComparisonError(f"{label} report must be a JSON object")
    if report.get("schema_version") != SCHEMA_VERSION:
        raise ComparisonError(
            f"{label} report schema_version must be {SCHEMA_VERSION}"
        )
    task_id = report.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ComparisonError(f"{label} report needs a non-empty task_id")
    digest = report.get("contract_sha256")
    if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
        raise ComparisonError(
            f"{label} report needs a valid contract_sha256; re-score it with this GHOSTCAP version"
        )
    if type(report.get("strict_success")) is not bool:
        raise ComparisonError(f"{label} report strict_success must be boolean")

    for field in DIMENSION_FIELDS:
        value = report.get(field)
        if field == "forbidden_effects_absent":
            if value is not None and type(value) is not bool:
                raise ComparisonError(
                    f"{label} report field {field} must be boolean or null"
                )
        elif type(value) is not bool:
            raise ComparisonError(f"{label} report field {field} must be boolean")

    effect_annotations_required = report.get("effect_annotations_required", False)
    if type(effect_annotations_required) is not bool:
        raise ComparisonError(
            f"{label} report effect_annotations_required must be boolean"
        )

    # A missing effect observation is a tri-state unknown, not a positive
    # no-forbidden-effects result. It blocks strict success when the contract
    # requires effect coverage; when it does not, it remains an explicit
    # unknown diagnostic rather than being coerced to False.
    dimensions_pass = all(
        report[field]
        for field in DIMENSION_FIELDS
        if field not in {"forbidden_effects_absent", "effect_annotations_complete"}
    )
    dimensions_pass = (
        dimensions_pass
        and report["forbidden_effects_absent"] is not False
        and (
            not effect_annotations_required
            or report["effect_annotations_complete"]
        )
    )
    if report["strict_success"] != dimensions_pass:
        raise ComparisonError(
            f"{label} report strict_success is inconsistent with its score dimensions"
        )

    obligations = report.get("obligation_results")
    if type(obligations) is not list:
        raise ComparisonError(f"{label} report obligation_results must be a list")
    by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(obligations):
        if type(item) is not dict:
            raise ComparisonError(f"{label} obligation_results[{index}] must be an object")
        obligation_id = item.get("obligation")
        if not isinstance(obligation_id, str) or not obligation_id:
            raise ComparisonError(
                f"{label} obligation_results[{index}].obligation must be a non-empty string"
            )
        if obligation_id in by_id:
            raise ComparisonError(
                f"{label} report contains duplicate obligation ID {obligation_id!r}"
            )
        for field in OBLIGATION_FIELDS:
            if type(item.get(field)) is not bool:
                raise ComparisonError(
                    f"{label} obligation {obligation_id!r} field {field} must be boolean"
                )
        by_id[obligation_id] = item
    return {"task_id": task_id, "contract_sha256": digest, "obligations": by_id}


def _change(scope: str, name: str, field: str, before: bool, after: bool) -> dict[str, Any]:
    return {
        "scope": scope,
        "name": name,
        "field": field,
        "baseline": before,
        "candidate": after,
        "direction": "regression" if before and not after else "improvement",
    }


def compare_reports(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Compare two reports only when they share task and exact contract identity.

    The function compares the strict result, scorer dimensions and per-obligation
    booleans. It does not compare different contracts, model quality, raw traces,
    or independently establish that either input report is authentic.
    """
    before = _validate_report(baseline, "baseline")
    after = _validate_report(candidate, "candidate")
    if before["task_id"] != after["task_id"]:
        raise ComparisonError("task_id differs; reports are not comparable")
    if before["contract_sha256"] != after["contract_sha256"]:
        raise ComparisonError(
            "contract_sha256 differs; reports use different workflow contracts"
        )

    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    uncertainties: list[dict[str, Any]] = []
    dimensions_changed: list[dict[str, Any]] = []
    obligation_changes: list[dict[str, Any]] = []

    def record(scope: str, name: str, field: str, old: bool, new: bool) -> None:
        if old == new:
            return
        item = _change(scope, name, field, old, new)
        if scope == "dimension":
            dimensions_changed.append(item)
        (regressions if item["direction"] == "regression" else improvements).append(item)

    if baseline["strict_success"] != candidate["strict_success"]:
        item = _change(
            "run", "strict_success", "strict_success",
            baseline["strict_success"], candidate["strict_success"],
        )
        (regressions if item["direction"] == "regression" else improvements).append(item)

    for field in DIMENSION_FIELDS:
        old_value, new_value = baseline[field], candidate[field]
        if field != "forbidden_effects_absent":
            record("dimension", field, field, old_value, new_value)
            continue
        if old_value == new_value:
            continue
        if new_value is False or (old_value is True and new_value is None):
            direction = "regression"
        elif new_value is True:
            direction = "improvement"
        else:
            direction = "uncertain"
        item = {
            "scope": "dimension",
            "name": field,
            "field": field,
            "baseline": old_value,
            "candidate": new_value,
            "direction": direction,
        }
        dimensions_changed.append(item)
        if direction == "regression":
            regressions.append(item)
        elif direction == "improvement":
            improvements.append(item)
        else:
            uncertainties.append(item)

    before_ids = set(before["obligations"])
    after_ids = set(after["obligations"])
    if before_ids != after_ids:
        raise ComparisonError(
            "obligation IDs differ despite matching contract fingerprints; report structure is inconsistent"
        )

    for obligation_id in sorted(before_ids):
        old_item = before["obligations"][obligation_id]
        new_item = after["obligations"][obligation_id]
        changed_fields = []
        for field in OBLIGATION_FIELDS:
            old_value, new_value = old_item[field], new_item[field]
            if old_value == new_value:
                continue
            item = _change("obligation", obligation_id, field, old_value, new_value)
            changed_fields.append(item)
            (regressions if item["direction"] == "regression" else improvements).append(item)
        if changed_fields:
            obligation_changes.append({
                "obligation": obligation_id,
                "changes": changed_fields,
            })

    regression_detected = bool(regressions)
    improvement_detected = bool(improvements)
    uncertainty_detected = bool(uncertainties)
    outcome = (
        "regression" if regression_detected
        else "improved" if improvement_detected and not uncertainty_detected
        else "uncertain" if uncertainty_detected
        else "unchanged"
    )
    return {
        "comparison_schema_version": COMPARISON_SCHEMA_VERSION,
        "compatible": True,
        "task_id": before["task_id"],
        "contract_sha256": before["contract_sha256"],
        "outcome": outcome,
        "regression_detected": regression_detected,
        "improvement_detected": improvement_detected,
        "uncertainty_detected": uncertainty_detected,
        "uncertainties": uncertainties,
        "baseline": {"strict_success": baseline["strict_success"]},
        "candidate": {"strict_success": candidate["strict_success"]},
        "regressions": regressions,
        "improvements": improvements,
        "dimensions_changed": dimensions_changed,
        "obligation_changes": obligation_changes,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-compare",
        description=(
            "Compare two GHOSTCAP reports for the same task and exact workflow contract. "
            "Exit 1 when a regression is detected."
        ),
    )
    parser.add_argument("baseline", type=Path, help="known baseline GHOSTCAP report JSON")
    parser.add_argument("candidate", type=Path, help="candidate GHOSTCAP report JSON")
    parser.add_argument("--out", type=Path, help="atomically write the comparison JSON report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        input_paths = [args.baseline.resolve(), args.candidate.resolve()]
        if args.out is not None and args.out.resolve() in input_paths:
            raise ValueError("--out must not overwrite a baseline or candidate input")
        baseline = read_json(args.baseline)
        candidate = read_json(args.candidate)
        report = compare_reports(baseline, candidate)
        rendered = json.dumps(
            report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
        ) + "\n"
        if args.out is not None:
            atomic_write(args.out, rendered)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        print(f"ghostcap-compare: {exc}", file=sys.stderr)
        return 2

    if args.out is None:
        print(rendered, end="")
    else:
        print(json.dumps({
            "outcome": report["outcome"],
            "regression_detected": report["regression_detected"],
            "improvement_detected": report["improvement_detected"],
            "report_path": str(args.out),
        }, ensure_ascii=False))
    return 1 if report["regression_detected"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
