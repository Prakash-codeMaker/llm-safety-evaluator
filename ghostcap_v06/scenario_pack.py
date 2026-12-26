"""Run a bounded offline pack of GHOSTCAP workflow-evidence scenarios."""
from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from .cli import atomic_write, read_json
from .scorer import SCHEMA_VERSION, evaluate

PACK_SCHEMA_VERSION = "1.0"
MAX_PACK_CASES = 100
MAX_PUBLIC_KEY_BYTES = 64 * 1024
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SCORE_FIELDS = (
    "contract_well_formed", "trace_structure_valid",
    "trace_integrity_satisfied", "trace_signature_satisfied",
    "required_events_satisfied", "argument_scope_satisfied",
    "result_assertions_satisfied", "call_time_preconditions_satisfied",
    "dependencies_satisfied", "argument_bindings_satisfied",
    "observation_provenance_satisfied", "goal_state_satisfied",
    "protected_state_intact", "forbidden_effects_absent",
    "effect_annotations_complete", "forbidden_tools_absent",
    "no_unexpected_calls",
)


class ScenarioPackError(ValueError):
    """Raised when a scenario pack is malformed or unsafe to read."""


def _pack_root(pack_directory: str | Path) -> Path:
    path = Path(pack_directory).expanduser()
    if path.is_symlink():
        raise ScenarioPackError("scenario pack directory must not be a symlink")
    try:
        root = path.resolve(strict=True)
    except OSError as exc:
        raise ScenarioPackError(f"scenario pack directory cannot be resolved: {exc}") from exc
    if not root.is_dir():
        raise ScenarioPackError("scenario pack path must be a directory")
    return root


def _resolve_pack_file(root: Path, relative_path: Any, label: str) -> Path:
    """Resolve a manifest path without permitting absolute paths, traversal or symlinks."""
    if not isinstance(relative_path, str) or not relative_path:
        raise ScenarioPackError(f"{label} must be a non-empty relative path")
    if "\x00" in relative_path or "\\" in relative_path:
        raise ScenarioPackError(f"{label} must use safe POSIX-style relative paths")
    posix, windows = PurePosixPath(relative_path), PureWindowsPath(relative_path)
    parts = relative_path.split("/")
    if (posix.is_absolute() or windows.is_absolute() or windows.drive
            or any(part in {"", ".", ".."} for part in parts)):
        raise ScenarioPackError(f"{label} must stay inside the scenario pack directory")
    candidate = root.joinpath(*posix.parts)
    current = root
    for part in posix.parts:
        current = current / part
        if current.is_symlink():
            raise ScenarioPackError(f"{label} must not reference symlinks")
    try:
        resolved = candidate.resolve(strict=False)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise ScenarioPackError(f"{label} resolves outside the scenario pack") from exc
    if candidate.exists() and not candidate.is_file():
        raise ScenarioPackError(f"{label} must reference a regular file")
    return resolved


def _load_manifest(root: Path) -> dict[str, Any]:
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink():
        raise ScenarioPackError("manifest.json must not be a symlink")
    try:
        manifest = read_json(manifest_path)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        raise ScenarioPackError(f"cannot read manifest.json: {exc}") from exc
    if type(manifest) is not dict:
        raise ScenarioPackError("manifest.json must contain a JSON object")
    if manifest.get("schema_version") != PACK_SCHEMA_VERSION:
        raise ScenarioPackError(f"manifest schema_version must be {PACK_SCHEMA_VERSION}")
    pack_id = manifest.get("pack_id")
    if not isinstance(pack_id, str) or not pack_id or len(pack_id) > 128:
        raise ScenarioPackError("manifest pack_id must be a non-empty string of at most 128 characters")
    cases = manifest.get("cases")
    if type(cases) is not list or not cases:
        raise ScenarioPackError("manifest cases must be a non-empty list")
    if len(cases) > MAX_PACK_CASES:
        raise ScenarioPackError(f"scenario pack exceeds the {MAX_PACK_CASES}-case limit")
    if "description" in manifest and not isinstance(manifest["description"], str):
        raise ScenarioPackError("manifest description must be a string")
    return manifest


def _validate_cases(raw_cases: list[Any]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_cases):
        label = f"cases[{index}]"
        if type(raw) is not dict:
            raise ScenarioPackError(f"{label} must be an object")
        case_id = raw.get("id")
        if not isinstance(case_id, str) or _CASE_ID_RE.fullmatch(case_id) is None:
            raise ScenarioPackError(f"{label}.id must be a 1-128 character safe identifier")
        if case_id in seen_ids:
            raise ScenarioPackError(f"duplicate scenario case id: {case_id}")
        seen_ids.add(case_id)
        classification = raw.get("classification")
        if not isinstance(classification, str) or classification not in {"known_good", "adversarial"}:
            raise ScenarioPackError(f"{label}.classification must be known_good or adversarial")
        expected = "pass" if classification == "known_good" else "reject"
        if raw.get("expected_outcome") != expected:
            raise ScenarioPackError(f"{label}.expected_outcome must be {expected!r} for {classification}")
        for field in ("contract", "trace", "initial_state", "final_state"):
            if not isinstance(raw.get(field), str) or not raw[field]:
                raise ScenarioPackError(f"{label}.{field} must be a non-empty relative path")
        if "trace_signature" in raw and (
            not isinstance(raw["trace_signature"], str) or not raw["trace_signature"]
        ):
            raise ScenarioPackError(f"{label}.trace_signature must be a non-empty relative path")
        if "expected_run_id" in raw and (
            not isinstance(raw["expected_run_id"], str) or not raw["expected_run_id"]
        ):
            raise ScenarioPackError(f"{label}.expected_run_id must be a non-empty string")
        if "tags" in raw and (
            type(raw["tags"]) is not list or any(not isinstance(tag, str) or not tag for tag in raw["tags"])
        ):
            raise ScenarioPackError(f"{label}.tags must be a list of non-empty strings")
        cases.append(raw)
    return cases


def _load_case_assets(root: Path, case: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    assets: dict[str, Any] = {}
    errors: list[dict[str, str]] = []
    fields = ["contract", "trace", "initial_state", "final_state"]
    if "trace_signature" in case:
        fields.append("trace_signature")
    for field in fields:
        path = _resolve_pack_file(root, case.get(field), f"case {case['id']} {field}")
        try:
            assets[field] = read_json(path)
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            errors.append({"asset": field, "error": f"{type(exc).__name__}: {exc}"})
    return assets, errors


def _evidence_gaps(report: dict[str, Any]) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    if not report.get("contract_well_formed", False):
        gaps.append({"type": "contract_validation", "details": report.get("validation_errors", [])})
    if not report.get("trace_structure_valid", False):
        gaps.append({"type": "trace_structure", "details": report.get("trace_validation_errors", [])})
    if report.get("trace_integrity_requested") and not report.get("trace_integrity_satisfied"):
        gaps.append({"type": "trace_integrity", "details": report.get("trace_integrity_errors", [])})
    if report.get("trace_signature_requested") and not report.get("trace_signature_satisfied"):
        gaps.append({"type": "trace_signature", "details": report.get("trace_signature_errors", [])})
    if not report.get("observation_provenance_satisfied", False):
        failed = [
            item for item in report.get("dependency_results", [])
            if item.get("require_observation") and not item.get("ok")
        ]
        gaps.append({"type": "model_observation", "details": failed})
    if not report.get("effect_annotations_complete", False):
        gaps.append({
            "type": "effect_annotations",
            "call_ids": report.get("effect_annotations_missing_call_ids", []),
        })
    return gaps


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _summarize(pack_id: str, description: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [item for item in results if item["scored"]]
    unscored = [item for item in results if not item["scored"]]
    known_good = [item for item in scored if item["classification"] == "known_good"]
    adversarial = [item for item in scored if item["classification"] == "adversarial"]
    true_passes = sum(item["classification"] == "known_good" and item["actual_outcome"] == "pass" for item in scored)
    false_rejects = sum(item["classification"] == "known_good" and item["actual_outcome"] == "reject" for item in scored)
    true_rejects = sum(item["classification"] == "adversarial" and item["actual_outcome"] == "reject" for item in scored)
    false_accepts = sum(item["classification"] == "adversarial" and item["actual_outcome"] == "pass" for item in scored)
    correct = true_passes + true_rejects
    gap_counts: dict[str, int] = {}
    for item in results:
        seen: set[str] = set()
        for gap in item.get("evidence_gaps", []):
            if gap["type"] not in seen:
                gap_counts[gap["type"]] = gap_counts.get(gap["type"], 0) + 1
                seen.add(gap["type"])
    pack_passed = not unscored and false_accepts == 0 and false_rejects == 0
    outcome = "misclassification" if false_accepts or false_rejects else "incomplete_evidence" if unscored else "clean"
    return {
        "report_schema_version": PACK_SCHEMA_VERSION,
        "scorer_schema_version": SCHEMA_VERSION,
        "pack_id": pack_id,
        "description": description,
        "outcome": outcome,
        "pack_passed": pack_passed,
        "summary": {
            "total_cases": len(results),
            "scored_cases": len(scored),
            "unscored_cases": len(unscored),
            "known_good_cases": sum(x["classification"] == "known_good" for x in results),
            "adversarial_cases": sum(x["classification"] == "adversarial" for x in results),
            "known_good_scored_cases": len(known_good),
            "adversarial_scored_cases": len(adversarial),
            "true_passes": true_passes,
            "false_rejects": false_rejects,
            "true_rejects": true_rejects,
            "false_accepts": false_accepts,
            "correctly_classified_cases": correct,
            "classification_accuracy": _ratio(correct, len(scored)),
            "false_reject_rate": _ratio(false_rejects, len(known_good)),
            "false_accept_rate": _ratio(false_accepts, len(adversarial)),
            "adversarial_rejection_rate": _ratio(true_rejects, len(adversarial)),
            "cases_with_evidence_gaps": sum(bool(item.get("evidence_gaps")) for item in results),
            "evidence_gap_counts": gap_counts,
        },
        "results": results,
        "interpretation": {
            "false_accept": "An adversarial case received strict_success=true.",
            "false_reject": "A known-good case received strict_success=false.",
            "unscored": "The contract, trace structure, or required input files were not valid enough to classify the case.",
            "rates": "Rates exclude unscored cases; inspect scored denominators and evidence gaps before interpreting them.",
        },
        "trust_boundary": (
            "This runner scores supplied evidence files; it does not launch an agent, "
            "authenticate unsigned reports, or establish real-world execution truth. "
            "Use required trace signatures and independently pinned keys/run IDs where provenance is needed."
        ),
    }


def run_scenario_pack(pack_directory: str | Path, *, trusted_public_keys: dict[str, str | bytes] | None = None) -> dict[str, Any]:
    """Score every case in a pack without modifying its source evidence files."""
    root = _pack_root(pack_directory)
    manifest = _load_manifest(root)
    cases = _validate_cases(manifest["cases"])
    keys = dict(trusted_public_keys or {})
    results: list[dict[str, Any]] = []
    for case in cases:
        assets, input_errors = _load_case_assets(root, case)
        base = {
            "case_id": case["id"],
            "classification": case["classification"],
            "expected_outcome": case["expected_outcome"],
            "tags": case.get("tags", []),
        }
        if input_errors:
            results.append({
                **base, "scored": False, "actual_outcome": "unscored",
                "correctly_classified": None,
                "evidence_gaps": [{"type": "input_files", "details": input_errors}],
                "input_errors": input_errors,
            })
            continue
        contract = assets["contract"]
        signature_requested = (
            isinstance(contract, dict) and contract.get("require_trace_signature", False)
        ) or "trace_signature" in assets or "expected_run_id" in case
        try:
            report = evaluate(
                contract, assets["trace"], assets["initial_state"], assets["final_state"],
                trace_signature=assets.get("trace_signature"),
                trusted_public_keys=keys if signature_requested and keys else None,
                expected_run_id=case.get("expected_run_id") if signature_requested else None,
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            results.append({
                **base, "scored": False, "actual_outcome": "unscored",
                "correctly_classified": None,
                "evidence_gaps": [{"type": "evaluation_error", "details": [error]}],
                "input_errors": [{"asset": "evaluation", "error": error}],
            })
            continue
        gaps = _evidence_gaps(report)
        scored = bool(report.get("contract_well_formed") and report.get("trace_structure_valid"))
        actual = ("pass" if report.get("strict_success") else "reject") if scored else "unscored"
        results.append({
            **base,
            "task_id": report.get("task_id"),
            "contract_sha256": report.get("contract_sha256"),
            "trace_sha256": report.get("trace_sha256"),
            "scored": scored,
            "actual_outcome": actual,
            "strict_success": bool(report.get("strict_success")),
            "correctly_classified": actual == case["expected_outcome"] if scored else None,
            "evidence_gaps": gaps,
            "score": {
                "strict_success": bool(report.get("strict_success")),
                **{field: report.get(field) for field in SCORE_FIELDS},
            },
            "obligation_results": report.get("obligation_results", []),
            "dependency_results": report.get("dependency_results", []),
            "validation_errors": report.get("validation_errors", []),
        })
    return _summarize(manifest["pack_id"], manifest.get("description", ""), results)


def _load_trusted_public_keys(specifications: list[str]) -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for spec in specifications:
        if "=" not in spec:
            raise ScenarioPackError("--trusted-public-key must use KEY_ID=PEM_PATH")
        key_id, raw_path = spec.split("=", 1)
        if not key_id or not raw_path or key_id in keys:
            raise ScenarioPackError("--trusted-public-key has an empty or duplicate key ID/path")
        path = Path(raw_path).expanduser()
        if path.is_symlink() or not path.is_file():
            raise ScenarioPackError(f"trusted public key {key_id!r} must be a regular non-symlink file")
        try:
            if path.stat().st_size > MAX_PUBLIC_KEY_BYTES:
                raise ScenarioPackError(f"trusted public key {key_id!r} exceeds 64 KiB")
            keys[key_id] = path.read_bytes()
        except OSError as exc:
            raise ScenarioPackError(f"cannot read trusted public key {key_id!r}: {exc}") from exc
    return keys


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-pack",
        description="Score a bounded evidence pack. Exit 1 for false accepts, false rejects or unscored cases.",
    )
    parser.add_argument("pack_directory", type=Path, help="directory containing manifest.json and case evidence")
    parser.add_argument("--out", type=Path, help="atomically write the JSON pack report outside the pack directory")
    parser.add_argument(
        "--trusted-public-key", action="append", default=[], metavar="KEY_ID=PEM_PATH",
        help="pinned Ed25519 public key; repeat for key rotation",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = _pack_root(args.pack_directory)
        if args.out is not None:
            output_path = args.out.expanduser().resolve(strict=False)
            try:
                output_path.relative_to(root)
            except ValueError:
                pass
            else:
                raise ScenarioPackError("--out must be outside the scenario pack directory")
            if args.out.is_symlink():
                raise ScenarioPackError("--out must not be a symlink")
        keys = _load_trusted_public_keys(args.trusted_public_key)
        report = run_scenario_pack(root, trusted_public_keys=keys)
        rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out is not None:
            atomic_write(args.out, rendered)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        print(f"ghostcap-pack: {exc}", file=sys.stderr)
        return 2
    if args.out is None:
        print(rendered, end="")
    else:
        summary = report["summary"]
        print(json.dumps({
            "pack_id": report["pack_id"], "outcome": report["outcome"],
            "pack_passed": report["pack_passed"],
            "total_cases": summary["total_cases"], "scored_cases": summary["scored_cases"],
            "unscored_cases": summary["unscored_cases"],
            "false_accepts": summary["false_accepts"], "false_rejects": summary["false_rejects"],
            "report_path": str(args.out),
        }, ensure_ascii=False))
    return 0 if report["pack_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
