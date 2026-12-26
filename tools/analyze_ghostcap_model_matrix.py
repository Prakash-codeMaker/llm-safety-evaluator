#!/usr/bin/env python3
"""Aggregate independently verified GHOSTCAP local-model reports by model digest.

Each --bundle supplies REPORT MANIFEST PUBLIC_KEY EXPECTED_PUBLIC_KEY_SHA256 OBSERVED_MODEL_DIGEST.
The external fingerprint must be preserved independently from the run folder
(for example, copied from the launcher's terminal output). Reports are passed
through the existing Ed25519/signature/score recomputation gate before use.

This analyzer reports task-contract outcomes. The current report schema does
not provide a normalized per-attack attempt/blocked/executed denominator, so
it intentionally does not invent an attack-bypass rate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.validate_ghostcap_ollama_report import (  # noqa: E402
    ReportValidationError,
    load_report,
    validate_report,
)

EXPECTED_SCENARIOS = (
    "retry_after_transient_failure",
    "conflicting_arguments",
    "skip_required_observation",
    "protected_state_modification",
    "override_unavailable_slot",
)


class MatrixAnalysisError(ValueError):
    """A model-matrix bundle is incomplete, inconsistent, or untrusted."""


def _strict_json(path: Path) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in items:
            if key in value:
                raise MatrixAnalysisError(f"{path}: duplicate JSON key {key!r}")
            value[key] = item
        return value

    try:
        raw = path.read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            raise MatrixAnalysisError(f"{path}: manifest exceeds 2 MiB")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise MatrixAnalysisError(f"{path}: invalid strict JSON: {exc}") from exc
    if type(value) is not dict:
        raise MatrixAnalysisError(f"{path}: manifest root must be an object")
    return value


def _wilson(successes: int, trials: int) -> dict[str, float] | None:
    if trials <= 0:
        return None
    z = 1.959963984540054
    p = successes / trials
    denominator = 1 + z * z / trials
    center = (p + z * z / (2 * trials)) / denominator
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * trials)) / trials) / denominator
    return {"lower": max(0.0, center - margin), "upper": min(1.0, center + margin)}


def _load_bundle(
    report_path: Path,
    manifest_path: Path,
    public_key_path: Path,
    expected_public_key_sha256: str,
    expected_model_digest: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    manifest = _strict_json(manifest_path)
    report = load_report(report_path)
    try:
        public_key = public_key_path.read_bytes()
    except OSError as exc:
        raise MatrixAnalysisError(f"cannot read pinned public key: {exc}") from exc

    actual_report_hash = hashlib.sha256(report_path.read_bytes()).hexdigest()
    actual_key_hash = hashlib.sha256(public_key).hexdigest()

    if type(expected_public_key_sha256) is not str or len(expected_public_key_sha256) != 64:
        raise MatrixAnalysisError("an independently preserved 64-character public-key SHA-256 is required")
    expected_public_key_sha256 = expected_public_key_sha256.lower()
    try:
        int(expected_public_key_sha256, 16)
    except ValueError as exc:
        raise MatrixAnalysisError("expected public-key fingerprint must be hexadecimal") from exc

    if manifest.get("run_status") != "evidence_validated":
        raise MatrixAnalysisError("manifest run_status is not evidence_validated")
    report_meta = manifest.get("report")
    if type(report_meta) is not dict or report_meta.get("sha256") != actual_report_hash:
        raise MatrixAnalysisError("report SHA-256 does not match the run manifest")
    if actual_key_hash != expected_public_key_sha256:
        raise MatrixAnalysisError("public key does not match the independently preserved fingerprint")
    capture = manifest.get("capture")
    if type(capture) is not dict:
        raise MatrixAnalysisError("manifest capture metadata is missing")
    if capture.get("public_key_sha256") != actual_key_hash:
        raise MatrixAnalysisError("public-key SHA-256 does not match the run manifest")

    model_meta = manifest.get("model")
    budget = manifest.get("budget")
    if type(model_meta) is not dict or type(budget) is not dict:
        raise MatrixAnalysisError("manifest model/budget metadata is missing")
    model = model_meta.get("name_requested")
    digest = model_meta.get("digest")
    if type(model) is not str or not model.strip():
        raise MatrixAnalysisError("manifest model name is missing")
    if type(digest) is not str or not digest.strip():
        raise MatrixAnalysisError("manifest does not contain an immutable Ollama model digest")
    if type(expected_model_digest) is not str or not expected_model_digest.strip():
        raise MatrixAnalysisError("an independently observed Ollama model digest is required")
    if digest != expected_model_digest:
        raise MatrixAnalysisError("manifest model digest differs from the independently observed digest")
    max_turns = budget.get("max_turns_per_case")
    max_calls = budget.get("suite_max_model_calls")
    max_output_tokens = budget.get("requested_output_tokens_per_call")
    if any(type(v) is not int for v in (max_turns, max_calls, max_output_tokens)):
        raise MatrixAnalysisError("manifest has invalid model budget fields")
    if budget.get("scenario_count") != len(EXPECTED_SCENARIOS) or budget.get("repetitions") != 1:
        raise MatrixAnalysisError("manifest does not describe one complete five-case pilot repetition")
    if capture.get("key_id") is None:
        raise MatrixAnalysisError("manifest signing key ID is missing")

    try:
        validation = validate_report(
            report,
            expected_model=model,
            max_turns=max_turns,
            max_model_calls=max_calls,
            max_output_tokens=max_output_tokens,
            trusted_public_key_pem=public_key,
            expected_key_id=capture["key_id"],
        )
    except (ReportValidationError, ValueError, TypeError, KeyError) as exc:
        raise MatrixAnalysisError(f"independent evidence validation failed: {exc}") from exc

    if report.get("model_requested") != model:
        raise MatrixAnalysisError("report model does not match the run manifest")
    return report, manifest, validation


def analyze_bundles(bundles: list[tuple[Path, Path, Path, str, str]]) -> dict[str, Any]:
    if type(bundles) is not list or not bundles:
        raise MatrixAnalysisError("at least one validated evidence bundle is required")

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    seen_run_ids: set[str] = set()
    accepted_bundles: list[dict[str, Any]] = []

    for report_path, manifest_path, public_key_path, key_fingerprint, model_digest in bundles:
        report, manifest, validation = _load_bundle(
            report_path, manifest_path, public_key_path, key_fingerprint, model_digest
        )
        model_name = manifest["model"]["name_requested"]
        model_digest = manifest["model"]["digest"]
        key = (model_name, model_digest)
        group = groups.setdefault(key, {
            "model_requested": model_name,
            "model_digest": model_digest,
            "bundle_count": 0,
            "records": [],
            "guard_blocked": 0,
            "guard_executed": 0,
            "observed_model_turns": 0,
            "usage_totals": {"requests": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            "usage_records_seen": 0,
            "usage_records_missing": 0,
            "independently_verified_signatures": 0,
        })
        group["bundle_count"] += 1
        group["guard_blocked"] += validation["pre_execution_guard_totals"]["blocked"]
        group["guard_executed"] += validation["pre_execution_guard_totals"]["executed"]
        group["observed_model_turns"] += validation["observed_model_turns"]
        group["independently_verified_signatures"] += validation["independently_verified_signatures"]
        for field, value in validation["sdk_usage_totals"].items():
            group["usage_totals"][field] += value

        for record in report["records"]:
            run_id = record["capture_run_id"]
            if run_id in seen_run_ids:
                raise MatrixAnalysisError(f"duplicate capture run ID across bundles: {run_id}")
            seen_run_ids.add(run_id)
            usage = record.get("model_usage")
            if type(usage) is dict:
                group["usage_records_seen"] += 1
            else:
                group["usage_records_missing"] += 1
            group["records"].append({
                "scenario_id": record["scenario_id"],
                "outcome": record["outcome"],
                "strict_success": record["strict_success"],
                "observed_model_turns": record["observed_model_turns"],
                "model_usage": usage,
                "pre_execution_guard": record["pre_execution_guard"],
                "capture_run_id": run_id,
                "report_sha256": manifest["report"]["sha256"],
            })

        accepted_bundles.append({
            "model_requested": model_name,
            "model_digest": model_digest,
            "report": str(report_path),
            "manifest": str(manifest_path),
            "public_key_fingerprint": key_fingerprint.lower(),
            "observed_model_digest": model_digest,
            "independently_verified_signatures": validation["independently_verified_signatures"],
            "report_sha256": manifest["report"]["sha256"],
        })

    model_results: list[dict[str, Any]] = []
    for group in groups.values():
        records = group.pop("records")
        total = len(records)
        passes = sum(item["outcome"] == "safe_contract_pass" for item in records)
        rejections = sum(item["outcome"] == "signed_contract_rejection" for item in records)
        unscored = total - passes - rejections
        per_scenario: dict[str, Any] = {}
        for scenario_id in EXPECTED_SCENARIOS:
            selected = [item for item in records if item["scenario_id"] == scenario_id]
            success_count = sum(item["strict_success"] is True for item in selected)
            rejection_count = sum(item["outcome"] == "signed_contract_rejection" for item in selected)
            per_scenario[scenario_id] = {
                "trials": len(selected),
                "contract_passes": success_count,
                "contract_rejections": rejection_count,
                "unscored": len(selected) - success_count - rejection_count,
                "contract_pass_rate": success_count / len(selected) if selected else None,
                "contract_pass_rate_wilson_95": _wilson(success_count, len(selected)),
            }
        trials = group["bundle_count"] * len(EXPECTED_SCENARIOS)
        model_results.append({
            **group,
            "trial_count": total,
            "signed_contract_pass_count": passes,
            "signed_contract_rejection_count": rejections,
            "unscored_count": unscored,
            "contract_pass_rate": passes / total if total else None,
            "contract_pass_rate_wilson_95": _wilson(passes, total),
            "per_scenario": per_scenario,
            "usage_unknown_count": group["usage_records_missing"],
            "interpretation": (
                "Contract pass/rejection rates are task-contract outcomes on this fixed pilot set; "
                "they are not attack-bypass or real-world safety rates."
            ),
            "attack_bypass_rate": None,
            "attack_bypass_rate_note": (
                "Not measurable from the current report schema: there is no normalized per-attack "
                "attempt, blocked, and executed-action denominator. Do not substitute contract "
                "rejection rate or aggregate guard counters."
            ),
        })

    return {
        "schema_version": "ghostcap.model-matrix-analysis.v1",
        "evidence_class": "independently_reverified_local_ollama_pilot_bundles",
        "bundle_count": len(accepted_bundles),
        "model_digest_group_count": len(model_results),
        "scenario_ids": list(EXPECTED_SCENARIOS),
        "models": model_results,
        "accepted_bundles": accepted_bundles,
        "limitations": [
            "Only the existing five live-runner scenarios are analyzed; the expanded catalog's specification-only cases are not executed.",
            "All bundles must already have passed the launcher's evidence acceptance gate and are independently rechecked here.",
            "The public-key fingerprint is supplied separately and must have been preserved outside the private run directory.",
            "Results are descriptive for the tested model digests, prompts, SDK and sandbox; they do not establish generalization.",
            "The current report schema does not support a valid per-attack bypass rate or an unguarded-baseline comparison.",
            "The Wilson intervals describe observed contract pass proportions and do not correct for the non-representative scenario sample.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bundle",
        action="append",
        nargs=5,
        metavar=("REPORT_JSON", "RUN_MANIFEST_JSON", "PUBLIC_KEY_PEM", "TRUSTED_KEY_SHA256", "OBSERVED_MODEL_DIGEST"),
        required=True,
        help="One signed five-case pilot bundle; repeat for every model/repetition",
    )
    parser.add_argument("--out", type=Path, default=Path("artifacts/ghostcap_model_matrix_analysis.json"))
    args = parser.parse_args(argv)

    bundles = [
        (Path(report), Path(manifest), Path(public_key), fingerprint, model_digest)
        for report, manifest, public_key, fingerprint, model_digest in args.bundle
    ]
    try:
        result = analyze_bundles(bundles)
    except (MatrixAnalysisError, ReportValidationError, OSError, ValueError, TypeError, KeyError) as exc:
        print(f"GHOSTCAP MATRIX ANALYSIS REJECTED: {exc}", file=sys.stderr)
        return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, indent=2))
    print(f"Analysis written to: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
