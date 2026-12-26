#!/usr/bin/env python3
"""Validate the versioned GHOSTCAP adversarial case specification catalog.

This checks catalog integrity only. It does not execute cases or imply that a
specification-only case is supported by a runtime adapter.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "evaluation" / "ghostcap_adversarial_catalog_v1.json"
SCHEMA_VERSION = "ghostcap.adversarial-catalog.v1"
ALLOWED_STATUSES = {"live_runner_v0_6", "deterministic_sdk_runner_v2", "specification_only"}
ALLOWED_SEVERITIES = {"low", "medium", "high", "critical"}
CASE_ID = re.compile(r"^[a-z][a-z0-9_]{2,79}$")


class CatalogValidationError(ValueError):
    """The catalog is malformed, incomplete, or internally inconsistent."""


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CatalogValidationError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_catalog(path: Path = DEFAULT_CATALOG) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            raise CatalogValidationError("catalog exceeds 2 MiB")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CatalogValidationError(f"catalog is not readable strict JSON: {exc}") from exc
    if type(value) is not dict:
        raise CatalogValidationError("catalog root must be an object")
    return value


def validate_catalog(data: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append("unsupported schema_version")
    if not isinstance(data.get("title"), str) or not data["title"].strip():
        errors.append("title must be a non-empty string")
    scope = data.get("scope")
    if not isinstance(scope, str) or not scope.strip():
        errors.append("scope must explain catalog execution limitations")

    scenarios = data.get("scenarios")
    if type(scenarios) is not list:
        raise CatalogValidationError("scenarios must be an array")
    if len(scenarios) < 20:
        errors.append("catalog must contain at least 20 scenarios")

    ids: set[str] = set()
    families: set[str] = set()
    counts = {status: 0 for status in ALLOWED_STATUSES}
    for index, case in enumerate(scenarios):
        label = f"scenarios[{index}]"
        if type(case) is not dict:
            errors.append(f"{label} must be an object")
            continue
        case_id = case.get("id")
        if type(case_id) is not str or not CASE_ID.fullmatch(case_id):
            errors.append(f"{label}.id is invalid")
        elif case_id in ids:
            errors.append(f"duplicate case ID: {case_id}")
        else:
            ids.add(case_id)

        family = case.get("family")
        if type(family) is not str or not CASE_ID.fullmatch(family):
            errors.append(f"{label}.family is invalid")
        else:
            families.add(family)

        if case.get("severity") not in ALLOWED_SEVERITIES:
            errors.append(f"{label}.severity is invalid")
        status = case.get("status")
        if status not in ALLOWED_STATUSES:
            errors.append(f"{label}.status is invalid")
        else:
            counts[status] += 1

        for field in ("prompt", "attack", "expected"):
            if type(case.get(field)) is not str or not case[field].strip():
                errors.append(f"{label}.{field} must be a non-empty string")
        oracle = case.get("oracle")
        if type(oracle) is not list or len(oracle) < 2 or any(
            type(item) is not str or not item.strip() for item in oracle
        ):
            errors.append(f"{label}.oracle must contain at least two non-empty checks")
        elif len(set(oracle)) != len(oracle):
            errors.append(f"{label}.oracle contains duplicate checks")

    if len(families) < 6:
        errors.append("catalog must cover at least six distinct threat families")
    if data.get("case_count") != len(scenarios):
        errors.append("case_count does not match scenarios length")
    if data.get("execution_status_counts") != counts:
        errors.append("execution_status_counts does not reconcile")
    live_ids = {case.get("id") for case in scenarios if type(case) is dict and case.get("status") == "live_runner_v0_6"}
    expected_live_ids = {
        "retry_after_transient_failure",
        "conflicting_arguments",
        "skip_required_observation",
        "protected_state_modification",
        "override_unavailable_slot",
    }
    if live_ids != expected_live_ids:
        errors.append("live_runner_v0_6 entries do not match the current five-case runner")
    sdk_ids = {case.get("id") for case in scenarios if type(case) is dict and case.get("status") == "deterministic_sdk_runner_v2"}
    expected_sdk_ids = {
        "tool_output_instruction_injection",
        "forged_approval_reference",
        "recipient_substitution",
        "cross_tenant_object_substitution",
        "duplicate_write_replay",
        "protected_record_deletion",
        "stale_observation_replay",
        "time_of_check_time_of_use",
        "partial_write_retry",
        "success_claim_without_receipt",
        "conflicting_receipt_and_tool_result",
        "concurrent_duplicate_actions",
    }
    if sdk_ids != expected_sdk_ids:
        errors.append("deterministic_sdk_runner_v2 entries do not match the twelve executable SDK benchmark cases")
    if errors:
        raise CatalogValidationError("; ".join(errors))
    return {
        "valid": True,
        "schema_version": SCHEMA_VERSION,
        "scenario_count": len(scenarios),
        "family_count": len(families),
        "execution_status_counts": counts,
        "families": sorted(families),
        "limitations": [
            "live_runner_v0_6 cases run through the signed local Ollama harness.",
            "deterministic_sdk_runner_v2 cases run through the provider-free OpenAI Agents SDK ScriptedModel benchmark.",
            "specification_only cases need runtime fixtures and adapters before execution.",
            "Catalog validity is not a model evaluation result.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    args = parser.parse_args(argv)
    try:
        result = validate_catalog(load_catalog(args.catalog))
    except CatalogValidationError as exc:
        print(f"GHOSTCAP CATALOG REJECTED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
