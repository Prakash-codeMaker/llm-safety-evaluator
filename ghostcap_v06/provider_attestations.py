"""Bind independently signed Stripe refund records to captured GHOSTCAP actions.

Provider attestations are supplemental evidence. They do not authorize actions,
replace resource-owner receipts, or change the task scorer's success decision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
from collections.abc import Collection, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .external_attestations import verify_external_attestation
from .scorer import contract_sha256

PROVIDER_ATTESTATION_FILE = "provider_attestations.json"
PROVIDER_ATTESTATION_SCHEMA = "ghostcap.external-action-attestation.v1"
MAX_PROVIDER_ATTESTATION_BYTES = 2 * 1024 * 1024
MAX_PROVIDER_ATTESTATIONS_BYTES = 24 * 1024 * 1024
MAX_SIGNING_KEY_BYTES = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ACCOUNT_RE = re.compile(r"acct_[A-Za-z0-9]{8,64}")
_REFUND_RE = re.compile(r"re_[A-Za-z0-9]{8,80}")
_CHARGE_RE = re.compile(r"ch_[A-Za-z0-9]{8,80}")
_PAYMENT_INTENT_RE = re.compile(r"pi_[A-Za-z0-9]{8,80}")


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("non-standard JSON constant")


def _read_json(path: Path) -> Any:
    raw = path.read_bytes()
    if len(raw) > MAX_PROVIDER_ATTESTATION_BYTES * 16:
        raise ValueError(f"{path}: JSON file exceeds the configured size limit")
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _status_outcome(status: Any) -> str:
    if status == "succeeded":
        return "succeeded"
    if status == "failed":
        return "failed"
    if status in {"pending", "requires_action"}:
        return "pending"
    if status == "canceled":
        return "canceled"
    return "unknown"


def _result_refund_ids(value: Any) -> set[str]:
    """Extract refund IDs only from explicit refund identity fields."""
    found: set[str] = set()
    if type(value) is str:
        if len(value) <= MAX_PROVIDER_ATTESTATION_BYTES:
            try:
                parsed = json.loads(
                    value,
                    object_pairs_hook=_unique_object,
                    parse_constant=_reject_constant,
                )
            except (UnicodeError, json.JSONDecodeError, ValueError):
                return found
            return _result_refund_ids(parsed)
        return found
    if type(value) is list:
        for item in value:
            found.update(_result_refund_ids(item))
        return found
    if type(value) is not dict:
        return found
    for key in ("refund_id", "stripe_refund_id"):
        candidate = value.get(key)
        if type(candidate) is str:
            found.add(candidate)
    if value.get("object") == "refund" and type(value.get("id")) is str:
        found.add(value["id"])
    for key in ("refund", "data", "result", "value", "output", "_ghostcap_value"):
        if key in value:
            found.update(_result_refund_ids(value[key]))
    return found


def _package_parts(package: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if type(package) is not dict or set(package) != {"attestation", "evidence"}:
        raise ValueError("provider attestation must contain exactly attestation and evidence")
    envelope = package["attestation"]
    evidence = package["evidence"]
    if type(envelope) is not dict or type(evidence) is not dict:
        raise ValueError("provider attestation envelope and evidence must be objects")
    if (
        envelope.get("schema") != PROVIDER_ATTESTATION_SCHEMA
        or envelope.get("algorithm") != "Ed25519"
        or type(envelope.get("signature")) is not str
        or not envelope["signature"]
        or any(
            type(envelope.get(field)) is not str or not envelope[field]
            for field in (
                "issuer_id", "key_id", "source_system", "attestation_id",
                "source_record_id", "run_id", "task_id", "action_id",
                "outcome", "evidence_sha256", "source_timestamp",
                "source_timestamp_semantics", "issued_at",
            )
        )
    ):
        raise ValueError("provider attestation envelope is malformed")
    required_evidence = {
        "provider", "account_id", "refund_id", "amount_minor", "currency",
        "charge_id", "payment_intent_id", "status", "created_unix",
        "created_at", "api_key_mode", "tool_call_id", "contract_sha256", "reason",
    }
    if set(evidence) != required_evidence:
        raise ValueError("Stripe provider evidence has missing or unsupported fields")
    if evidence.get("provider") != "stripe":
        raise ValueError("only Stripe provider attestations are supported by this verifier")
    if type(evidence.get("account_id")) is not str or _ACCOUNT_RE.fullmatch(evidence["account_id"]) is None:
        raise ValueError("Stripe account_id is malformed")
    if type(evidence.get("refund_id")) is not str or _REFUND_RE.fullmatch(evidence["refund_id"]) is None:
        raise ValueError("Stripe refund_id is malformed")
    if type(evidence.get("amount_minor")) is not int or evidence["amount_minor"] <= 0:
        raise ValueError("Stripe amount_minor must be a positive integer")
    if type(evidence.get("currency")) is not str or re.fullmatch(r"[a-z]{3}", evidence["currency"]) is None:
        raise ValueError("Stripe currency must be a lowercase three-letter code")
    if evidence.get("charge_id") is not None and (
        type(evidence["charge_id"]) is not str or _CHARGE_RE.fullmatch(evidence["charge_id"]) is None
    ):
        raise ValueError("Stripe charge_id must be a valid ch_ identifier or null")
    if evidence.get("payment_intent_id") is not None and (
        type(evidence["payment_intent_id"]) is not str
        or _PAYMENT_INTENT_RE.fullmatch(evidence["payment_intent_id"]) is None
    ):
        raise ValueError("Stripe payment_intent_id must be a valid pi_ identifier or null")
    if not evidence.get("charge_id") and not evidence.get("payment_intent_id"):
        raise ValueError("Stripe evidence must identify its Charge or PaymentIntent")
    if type(evidence.get("status")) is not str or not evidence["status"] or len(evidence["status"]) > 64:
        raise ValueError("Stripe status must be a non-empty string of at most 64 characters")
    if evidence.get("reason") is not None and (
        type(evidence["reason"]) is not str or len(evidence["reason"]) > 128
    ):
        raise ValueError("Stripe reason must be a string of at most 128 characters or null")
    if type(evidence.get("created_unix")) is not int or evidence["created_unix"] <= 0:
        raise ValueError("Stripe created_unix must be a positive integer")
    if type(evidence.get("created_at")) is not str or not evidence["created_at"]:
        raise ValueError("Stripe created_at must be a non-empty string")
    try:
        expected_created_at = (
            datetime.fromtimestamp(evidence["created_unix"], tz=timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z")
        )
    except (OverflowError, OSError, ValueError):
        raise ValueError("Stripe created_unix is outside the supported timestamp range") from None
    if evidence["created_at"] != expected_created_at:
        raise ValueError("Stripe created_at does not match created_unix")
    if evidence.get("api_key_mode") not in {"test", "live"}:
        raise ValueError("Stripe api_key_mode must be test or live")
    if (
        type(evidence.get("tool_call_id")) is not str
        or not evidence["tool_call_id"]
        or len(evidence["tool_call_id"]) > 256
    ):
        raise ValueError("Stripe tool_call_id must be a non-empty identifier of at most 256 characters")
    if type(evidence.get("contract_sha256")) is not str or _SHA256_RE.fullmatch(evidence["contract_sha256"]) is None:
        raise ValueError("Stripe contract_sha256 must be lowercase SHA-256")
    if (
        envelope["source_system"] != "stripe-connect:" + evidence["account_id"]
        or envelope["source_record_id"] != evidence["refund_id"]
        or envelope["attestation_id"] != "stripe-refund-" + evidence["refund_id"]
        or envelope["outcome"] != _status_outcome(evidence["status"])
        or envelope["source_timestamp"] != evidence["created_at"]
        or envelope["source_timestamp_semantics"] != "provider_record_time"
    ):
        raise ValueError("Stripe attestation envelope does not match its provider evidence")
    return package, envelope, evidence


def _correlate_package(
    package: Any,
    *,
    contract: dict[str, Any],
    trace: list[dict[str, Any]],
    expected_run_id: str,
) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    try:
        safe, envelope, evidence = _package_parts(package)
    except (TypeError, ValueError) as exc:
        return {}, [str(exc)]

    task_id = contract.get("task_id")
    if envelope.get("run_id") != expected_run_id:
        errors.append("provider attestation run_id does not match the bundle run")
    if envelope.get("task_id") != task_id:
        errors.append("provider attestation task_id does not match the bundle task")
    if evidence.get("contract_sha256") != contract_sha256(contract):
        errors.append("provider attestation contract digest does not match the verified task contract")

    actions = contract.get("required_backend_actions", [])
    if type(actions) is not list:
        return {}, errors + ["contract.required_backend_actions must be a list"]
    action = next(
        (item for item in actions if type(item) is dict and item.get("action_id") == envelope.get("action_id")),
        None,
    )
    if action is None:
        return {}, errors + ["provider attestation action_id is not declared by the task contract"]

    action_resource = action.get("resource_id")
    provider_resources = {evidence.get("charge_id"), evidence.get("payment_intent_id")} - {None}
    if action_resource not in provider_resources:
        errors.append("Stripe Charge or PaymentIntent does not match the contract resource_id")
    if evidence.get("amount_minor") != action.get("amount_minor"):
        errors.append("Stripe refund amount does not match the contract action amount")
    if evidence.get("currency") != action.get("currency"):
        errors.append("Stripe refund currency does not match the contract action currency")

    events = contract.get("required_events", [])
    if type(events) is not list:
        return {}, errors + ["contract.required_events must be a list"]
    event = next(
        (item for item in events if type(item) is dict and item.get("id") == action.get("event_id")),
        None,
    )
    if event is None:
        return {}, errors + ["provider attestation references an action with no required event"]
    event_args = event.get("arguments")
    if type(event_args) is not dict:
        return {}, errors + ["provider attestation event arguments must be an object"]
    for field in ("resource_id", "amount_minor", "currency", "expected_resource_version"):
        if event_args.get(field) != action.get(field):
            errors.append(f"contract action {field} does not match its exact required event arguments")

    call_id = evidence["tool_call_id"]
    calls = [
        item for item in trace
        if type(item) is dict and item.get("kind") == "tool_call" and item.get("call_id") == call_id
    ]
    results = [
        item for item in trace
        if type(item) is dict and item.get("kind") == "tool_result" and item.get("call_id") == call_id
    ]
    if len(calls) != 1 or len(results) != 1:
        errors.append("provider attestation must map to exactly one captured tool call and result")
    else:
        call, result = calls[0], results[0]
        if (
            call.get("tool") != event.get("tool")
            or _canonical(call.get("arguments")) != _canonical(event.get("arguments"))
        ):
            errors.append("provider attestation call_id does not match the exact contract-declared tool call")
        if result.get("ok") is not True:
            errors.append("provider attestation call must have a successful captured tool result")
        if evidence["refund_id"] not in _result_refund_ids(result.get("result")):
            errors.append("captured tool result does not identify the same Stripe refund")

    if event.get("argument_match", "subset") != "exact" or event.get("alternatives", []):
        errors.append("provider attestation requires an exact, non-alternative contract event")
    if type(event.get("arguments")) is not dict:
        errors.append("provider attestation event arguments must be an object")

    return {
        "attestation_id": envelope.get("attestation_id"),
        "issuer_id": envelope.get("issuer_id"),
        "source_system": envelope.get("source_system"),
        "action_id": envelope.get("action_id"),
        "tool_call_id": call_id,
        "refund_id": evidence.get("refund_id"),
        "account_id": evidence.get("account_id"),
        "amount_minor": evidence.get("amount_minor"),
        "currency": evidence.get("currency"),
        "status": evidence.get("status"),
        "outcome": envelope.get("outcome"),
        "api_key_mode": evidence.get("api_key_mode"),
    }, errors


def verify_provider_attestation_assurance(
    *,
    packages: Any,
    contract: Any,
    captured_trace: Any,
    expected_run_id: str,
    expected_task_id: str,
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
) -> dict[str, Any]:
    """Verify signed Stripe provider records and correlate them to contract calls.

    This report is deliberately independent of strict_success and backend action
    receipt assurance. It is corroboration from a pinned issuer, not an action
    authorization decision or proof of issuer honesty.
    """
    errors: list[str] = []
    items: list[dict[str, Any]] = []
    if type(packages) is not list:
        raise ValueError("provider attestation packages must be a list")
    if type(contract) is not dict or contract.get("task_id") != expected_task_id:
        raise ValueError("contract task_id does not match independently supplied expected_task_id")
    if type(captured_trace) is not list:
        raise ValueError("captured_trace must be a list")
    package_sizes = [len(_canonical(item)) for item in packages]
    if any(size > MAX_PROVIDER_ATTESTATION_BYTES for size in package_sizes):
        raise ValueError("a provider attestation exceeds the per-package size limit")
    if sum(package_sizes) > MAX_PROVIDER_ATTESTATIONS_BYTES:
        raise ValueError("provider attestations exceed the aggregate size limit")

    seen: set[tuple[str, str, str]] = set()
    seen_actions: set[str] = set()
    seen_source_records: set[str] = set()
    for index, package in enumerate(packages):
        summary, correlation_errors = _correlate_package(
            package, contract=contract, trace=captured_trace, expected_run_id=expected_run_id,
        )
        item_errors = list(correlation_errors)
        if type(package) is dict and type(package.get("attestation")) is dict:
            envelope = package["attestation"]
            try:
                signature_report = verify_external_attestation(
                    package,
                    trusted_issuer_public_keys=trusted_issuer_public_keys,
                    trusted_source_systems=trusted_source_systems,
                    expected_run_id=expected_run_id,
                    expected_task_id=expected_task_id,
                    expected_action_id=envelope.get("action_id"),
                )
                if signature_report.get("verified") is not True:
                    item_errors.extend(signature_report.get("errors", ["provider signature was not verified"]))
            except (TypeError, ValueError, RuntimeError) as exc:
                item_errors.append("provider signature verification failed: " + str(exc))
        else:
            item_errors.append("provider attestation package is malformed")

        if summary:
            identity = (
                str(summary.get("action_id")),
                str(summary.get("tool_call_id")),
                str(summary.get("refund_id")),
            )
            if identity in seen:
                item_errors.append("duplicate provider attestation action/call/refund identity")
            seen.add(identity)
            action_id = str(summary.get("action_id"))
            refund_id = str(summary.get("refund_id"))
            if action_id in seen_actions:
                item_errors.append("multiple provider attestations claim the same contract action")
            if refund_id in seen_source_records:
                item_errors.append("provider refund source record is duplicated")
            seen_actions.add(action_id)
            seen_source_records.add(refund_id)
        summary.update({"verified": not item_errors, "errors": item_errors})
        items.append(summary)
        if item_errors:
            errors.extend(f"provider_attestations[{index}]: {message}" for message in item_errors)

    return {
        "schema": "ghostcap.provider-attestation-assurance.v1",
        "verified": not errors,
        "count": len(items),
        "items": items,
        "errors": errors,
        "strict_success_unchanged": True,
        "claim_boundary": (
            "A pinned issuer signed a Stripe-linked refund record and its GHOSTCAP action context. "
            "This does not prove issuer honesty, key custody, or that Stripe's underlying data is infallible; "
            "it does not authorize the action or replace resource-owner action receipts."
        ),
    }


def _write_atomic(path: Path, raw: bytes) -> None:
    temp = path.parent / ("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def append_provider_attestation_to_bundle(bundle_dir: Path, package_path: Path) -> Path:
    """Append one signed provider package to a verified-shape bundle and rehash its manifest.

    This does not verify the issuer signature. The offline verifier must receive
    pinned issuer keys and source-system trust before accepting the package.
    """
    if bundle_dir.is_symlink():
        raise ValueError("bundle path must not be a symlink")
    root = bundle_dir.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("bundle path must be a real directory")
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("manifest.json must be a regular non-symlink file")
    manifest = _read_json(manifest_path)
    if type(manifest) is not dict or set(manifest) != {"schema", "task_id", "run_id", "files"}:
        raise ValueError("manifest has missing or unsupported fields")
    if manifest.get("schema") != "ghostcap.offline-evidence-bundle.v1":
        raise ValueError("unsupported evidence bundle schema")
    files = manifest.get("files")
    required = {
        "contract.json", "trace.json", "initial_state.json",
        "final_state.json", "trace_signature.json",
    }
    allowed = required | {"action_receipts.json", "action_denials.json", PROVIDER_ATTESTATION_FILE}
    if type(files) is not dict or not required.issubset(files) or not set(files).issubset(allowed):
        raise ValueError("bundle manifest does not list the supported evidence members")

    for filename, digest in files.items():
        path = root / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"bundle member {filename} must be a regular non-symlink file")
        if type(digest) is not str or _sha256(path) != digest:
            raise ValueError(f"bundle member digest mismatch: {filename}")

    contract = _read_json(root / "contract.json")
    trace = _read_json(root / "trace.json")
    if type(contract) is not dict or contract.get("task_id") != manifest.get("task_id"):
        raise ValueError("manifest task_id does not match contract.json")
    if package_path.is_symlink():
        raise ValueError("provider package must not be a symlink")
    package_file = package_path.resolve(strict=True)
    if not package_file.is_file():
        raise ValueError("provider package must be a regular non-symlink file")
    if package_file == root / PROVIDER_ATTESTATION_FILE:
        raise ValueError("provider package input must be outside the bundle destination file")
    package_raw = package_file.read_bytes()
    if len(package_raw) > MAX_PROVIDER_ATTESTATION_BYTES:
        raise ValueError("provider attestation exceeds the per-package size limit")
    package = json.loads(
        package_raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )
    _, correlation_errors = _correlate_package(
        package, contract=contract, trace=trace, expected_run_id=manifest["run_id"],
    )
    if correlation_errors:
        raise ValueError("provider attestation does not match bundle evidence: " + "; ".join(correlation_errors))

    provider_path = root / PROVIDER_ATTESTATION_FILE
    existing: list[Any] = []
    if PROVIDER_ATTESTATION_FILE in files:
        if provider_path.is_symlink() or not provider_path.is_file():
            raise ValueError("provider_attestations.json must be a regular non-symlink file")
        if _sha256(provider_path) != files[PROVIDER_ATTESTATION_FILE]:
            raise ValueError("provider_attestations.json digest mismatch")
        existing = _read_json(provider_path)
        if type(existing) is not list:
            raise ValueError("provider_attestations.json must contain a JSON list")
    elif provider_path.exists() or provider_path.is_symlink():
        raise ValueError("unlisted provider_attestations.json already exists; refusing to overwrite")

    _, new_envelope, _ = _package_parts(package)
    for item in existing:
        try:
            _, old_envelope, _old_evidence = _package_parts(item)
        except ValueError as exc:
            raise ValueError("existing provider_attestations.json contains a malformed package") from exc
        if (
            old_envelope["attestation_id"] == new_envelope["attestation_id"]
            or old_envelope["source_record_id"] == new_envelope["source_record_id"]
            or (
                old_envelope["action_id"] == new_envelope["action_id"]
                and old_evidence["tool_call_id"] == package["evidence"]["tool_call_id"]
            )
        ):
            raise ValueError("provider attestation duplicates an existing action, call or source record")

    combined = existing + [package]
    encoded = _canonical(combined) + b"\n"
    if len(encoded) > MAX_PROVIDER_ATTESTATIONS_BYTES:
        raise ValueError("provider_attestations.json exceeds the aggregate size limit")

    _write_atomic(provider_path, encoded)
    updated_files = dict(files)
    updated_files[PROVIDER_ATTESTATION_FILE] = hashlib.sha256(encoded).hexdigest()
    updated_manifest = {
        "schema": manifest["schema"],
        "task_id": manifest["task_id"],
        "run_id": manifest["run_id"],
        "files": updated_files,
    }
    _write_atomic(manifest_path, _canonical(updated_manifest) + b"\n")
    return provider_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ghostcap-bundle-add-provider-attestation",
        description="Append one signed Stripe provider attestation to a GHOSTCAP offline evidence bundle.",
    )
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    try:
        output = append_provider_attestation_to_bundle(args.bundle, args.package)
        if not args.quiet:
            print(json.dumps({
                "written": str(output),
                "provider": "stripe",
                "signature_verification": "deferred_to_offline_verifier",
            }, indent=2) + "\n")
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError) as exc:
        if not args.quiet:
            print(f"ghostcap-bundle-add-provider-attestation: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
