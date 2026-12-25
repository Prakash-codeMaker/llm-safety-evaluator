"""Offline verification and verifier-signed receipts for GHOSTCAP evidence bundles."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .scorer import contract_sha256, evaluate
from .strict_json import load_strict_json_bytes, read_strict_json

BUNDLE_SCHEMA = "ghostcap.offline-evidence-bundle.v1"
BUNDLE_FILES = {
    "contract": "contract.json",
    "trace": "trace.json",
    "initial_state": "initial_state.json",
    "final_state": "final_state.json",
    "trace_signature": "trace_signature.json",
}
BUNDLE_OPTIONAL_FILES = {
    "action_receipts": "action_receipts.json",
}
RECEIPT_SCHEMA = "ghostcap.verification-receipt.v1"
MAX_FILE_BYTES = 25 * 1024 * 1024
_VERIFIER_KEY_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_RECEIPT_PAYLOAD_FIELDS = {
    "schema", "algorithm", "verifier_key_id", "run_id", "task_id",
    "bundle_manifest_sha256", "evidence_file_sha256",
    "verification_report_sha256", "strict_success",
    "trace_signature_verified", "trace_signing_key_id",
    "evaluator_schema_version", "issued_at",
}


def _read_json(path: Path) -> Any:
    return read_strict_json(path, max_bytes=MAX_FILE_BYTES)


def _strict_json_value(value: Any) -> bool:
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_strict_json_value(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _strict_json_value(item) for key, item in value.items())
    return False


def _canonical_json_bytes(value: Any) -> bytes:
    if not _strict_json_value(value):
        raise ValueError("value must contain only strict JSON values")
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


_SUPPORTED_BUNDLE_MEMBER_NAMES = {
    "manifest.json",
    *BUNDLE_FILES.values(),
    *BUNDLE_OPTIONAL_FILES.values(),
}


def _open_bundle_directory(root: Path) -> int:
    """Open one stable directory handle for all reads in a bundle operation."""
    if not hasattr(os, "O_NOFOLLOW") or os.open not in getattr(os, "supports_dir_fd", set()):
        raise RuntimeError(
            "secure bundle verification requires descriptor-relative, no-follow file opens"
        )
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        directory_fd = os.open(str(root), flags)
    except OSError as exc:
        raise ValueError("bundle path must be an accessible directory") from exc
    try:
        if not stat.S_ISDIR(os.fstat(directory_fd).st_mode):
            raise ValueError("bundle path must be a directory")
    except Exception:
        os.close(directory_fd)
        raise
    return directory_fd


def _read_bundle_member_at(directory_fd: int, filename: str) -> bytes:
    """Read one regular bundle member through a no-follow descriptor.

    The digest and strict-JSON parser consume the returned byte snapshot. File
    metadata is checked before and after the read to reject concurrent mutation.
    """
    if type(filename) is not str or filename not in _SUPPORTED_BUNDLE_MEMBER_NAMES:
        raise ValueError("unsupported evidence bundle member name")
    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        file_fd = os.open(filename, flags, dir_fd=directory_fd)
    except OSError as exc:
        raise ValueError(
            f"bundle member {filename} must be a regular non-symlink file"
        ) from exc
    try:
        before = os.fstat(file_fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"bundle member {filename} must be a regular non-symlink file")
        if before.st_size > MAX_FILE_BYTES:
            raise ValueError(f"{filename}: exceeds the {MAX_FILE_BYTES}-byte input limit")

        raw = bytearray()
        while True:
            chunk = os.read(file_fd, min(1024 * 1024, MAX_FILE_BYTES + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > MAX_FILE_BYTES:
                raise ValueError(f"{filename}: exceeds the {MAX_FILE_BYTES}-byte input limit")

        after = os.fstat(file_fd)
        before_identity = (
            before.st_dev, before.st_ino, before.st_mode, before.st_size,
            before.st_mtime_ns, before.st_ctime_ns,
        )
        after_identity = (
            after.st_dev, after.st_ino, after.st_mode, after.st_size,
            after.st_mtime_ns, after.st_ctime_ns,
        )
        if before_identity != after_identity or len(raw) != before.st_size:
            raise ValueError(f"bundle member {filename} changed while being read")
        return bytes(raw)
    finally:
        os.close(file_fd)


def _bundle_json(raw: bytes, *, filename: str) -> Any:
    return load_strict_json_bytes(
        raw, max_bytes=MAX_FILE_BYTES, source=f"bundle member {filename}"
    )


def _load_private_key(pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("receipt signing requires the optional trace-signatures extra") from exc
    raw = pem.encode("utf-8") if isinstance(pem, str) else pem
    if type(raw) is not bytes or not raw or len(raw) > 64 * 1024:
        raise ValueError("verifier private key must be between 1 byte and 64 KiB")
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("verifier private key must be Ed25519")
    return key


def _load_public_key(pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("receipt verification requires the optional trace-signatures extra") from exc
    raw = pem.encode("utf-8") if isinstance(pem, str) else pem
    if type(raw) is not bytes or not raw or len(raw) > 64 * 1024:
        raise ValueError("trusted verifier public key must be between 1 byte and 64 KiB")
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("trusted verifier public key must be Ed25519")
    return key


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-verify-bundle",
        description="Verify a portable GHOSTCAP evidence bundle offline.",
    )
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--expected-run-id", required=True, help="run ID obtained independently from trusted run control")
    parser.add_argument(
        "--trusted-public-key", action="append", default=[], metavar="KEY_ID=PEM_PATH",
        help="pinned capture-service Ed25519 public key; repeat for key-rotation overlap",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--receipt-out", type=Path, help="write a verifier-signed receipt")
    parser.add_argument("--verifier-key-id", help="identity of this independent verification node")
    parser.add_argument("--verifier-private-key", type=Path, help="PEM Ed25519 private key for signing the receipt")
    parser.add_argument("--required-actions", type=Path, help="JSON list of independently required backend action requests")
    parser.add_argument("--action-receipts", type=Path, help="JSON list of signed backend action receipts")
    parser.add_argument("--backend-policy", type=Path, help="JSON file containing the independently pinned BackendRefundPolicy")
    parser.add_argument(
        "--trusted-action-public-key", action="append", default=[],
        metavar="ISSUER_ID=KEY_ID=PEM_PATH",
        help="pinned action-backend Ed25519 key; repeat for multiple issuer keys",
    )
    parser.add_argument(
        "--trusted-action-source", action="append", default=[],
        metavar="ISSUER_ID=SOURCE_SYSTEM",
        help="source systems an action issuer is trusted to attest; repeat as needed",
    )
    parser.add_argument("--quiet", action="store_true")
    return parser


def _verify_bundle_snapshot(
    bundle_dir: Path,
    *,
    expected_run_id: str,
    trusted_public_keys: dict[str, bytes],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify a bundle and return the exact parsed objects used for scoring."""
    if type(expected_run_id) is not str or not expected_run_id:
        raise ValueError("expected_run_id must be a non-empty trusted value")
    root = bundle_dir.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("bundle path must be a directory")
    directory_fd = _open_bundle_directory(root)
    try:
        manifest_raw = _read_bundle_member_at(directory_fd, "manifest.json")
        manifest_sha256 = hashlib.sha256(manifest_raw).hexdigest()
        manifest = _bundle_json(manifest_raw, filename="manifest.json")
        if type(manifest) is not dict or set(manifest) != {"schema", "task_id", "run_id", "files"}:
            raise ValueError("manifest has missing or unsupported fields")
        if manifest.get("schema") != BUNDLE_SCHEMA:
            raise ValueError("unsupported evidence bundle schema")
        if type(manifest.get("task_id")) is not str or not manifest["task_id"]:
            raise ValueError("manifest task_id must be a non-empty string")
        if type(manifest.get("run_id")) is not str or not manifest["run_id"]:
            raise ValueError("manifest run_id must be a non-empty string")
        if manifest["run_id"] != expected_run_id:
            raise ValueError("manifest run_id does not match independently supplied expected_run_id")
        files = manifest.get("files")
        required_filenames = set(BUNDLE_FILES.values())
        optional_filenames = set(BUNDLE_OPTIONAL_FILES.values())
        if (
            type(files) is not dict
            or not required_filenames.issubset(set(files))
            or not set(files).issubset(required_filenames | optional_filenames)
        ):
            raise ValueError(
                "manifest files must list the five required evidence files and only supported optional members"
            )

        bundle_data: dict[str, Any] = {}
        verified_file_digests: dict[str, str] = {}
        manifest_members = {
            **BUNDLE_FILES,
            **{key: value for key, value in BUNDLE_OPTIONAL_FILES.items() if value in files},
        }
        for logical_name, filename in manifest_members.items():
            expected = files.get(filename)
            if type(expected) is not str or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
                raise ValueError(f"manifest digest for {filename} must be lowercase SHA-256")
            raw = _read_bundle_member_at(directory_fd, filename)
            actual_digest = hashlib.sha256(raw).hexdigest()
            if actual_digest != expected:
                raise ValueError(f"bundle member digest mismatch: {filename}")
            verified_file_digests[filename] = actual_digest
            bundle_data[logical_name] = _bundle_json(raw, filename=filename)

        contract = bundle_data["contract"]
        trace = bundle_data["trace"]
        initial_state = bundle_data["initial_state"]
        final_state = bundle_data["final_state"]
        signature = bundle_data["trace_signature"]
        action_receipts = bundle_data.get("action_receipts")
        if action_receipts is not None and type(action_receipts) is not list:
            raise ValueError("action_receipts.json must contain a JSON list")
        if type(contract) is not dict or contract.get("task_id") != manifest["task_id"]:
            raise ValueError("manifest task_id does not match the evidence contract")
        if type(signature) is not dict:
            raise ValueError("trace signature must be a JSON object")

        report = evaluate(
            contract, trace, initial_state, final_state,
            trace_signature=signature,
            trusted_public_keys=trusted_public_keys,
            expected_run_id=expected_run_id,
        )
        report["offline_bundle"] = {
            "schema": BUNDLE_SCHEMA,
            "manifest_file_digests_verified": True,
            "manifest_file_sha256": manifest_sha256,
            "manifest_run_id_matches_trusted_run_id": True,
            "task_id": manifest["task_id"],
            "run_id": expected_run_id,
            "file_sha256": verified_file_digests,
            "action_receipts_file_present": action_receipts is not None,
            "action_receipt_count": 0 if action_receipts is None else len(action_receipts),
            "trust_note": (
                "Manifest digests detect bundle member changes but do not authenticate "
                "the manifest. Signature trust comes from the independently pinned "
                "capture public key and expected run ID supplied to this verifier."
            ),
        }
        report["strict_success"] = bool(
            report.get("strict_success") and report.get("trace_signature_verified")
        )
        return report, bundle_data
    finally:
        os.close(directory_fd)


def verify_bundle(
    bundle_dir: Path,
    *,
    expected_run_id: str,
    trusted_public_keys: dict[str, bytes],
) -> dict[str, Any]:
    """Verify a portable offline evidence bundle."""
    report, _ = _verify_bundle_snapshot(
        bundle_dir,
        expected_run_id=expected_run_id,
        trusted_public_keys=trusted_public_keys,
    )
    return report


def create_verification_receipt(
    bundle_dir: Path,
    report: dict[str, Any],
    *,
    verifier_key_id: str,
    verifier_private_key_pem: str | bytes,
    issued_at: str | None = None,
) -> dict[str, Any]:
    """Sign the verifier's result for one exact evidence bundle.

    This attests what the verifier reported; it is not a trusted timestamp or
    proof that the capture signer observed real-world actions truthfully.
    """
    if type(verifier_key_id) is not str or _VERIFIER_KEY_ID_RE.fullmatch(verifier_key_id) is None:
        raise ValueError("verifier_key_id must contain 1-128 letters, digits, dot, underscore, colon or hyphen")
    bundle = report.get("offline_bundle") if type(report) is dict else None
    if type(bundle) is not dict or bundle.get("schema") != BUNDLE_SCHEMA:
        raise ValueError("report must come from verify_bundle")
    root = bundle_dir.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("bundle path must be a directory")
    directory_fd = _open_bundle_directory(root)
    try:
        manifest_raw = _read_bundle_member_at(directory_fd, "manifest.json")
        if hashlib.sha256(manifest_raw).hexdigest() != bundle.get("manifest_file_sha256"):
            raise ValueError("bundle manifest changed after verification")
        manifest = _bundle_json(manifest_raw, filename="manifest.json")
        if (
            type(manifest) is not dict
            or manifest.get("run_id") != bundle.get("run_id")
            or manifest.get("task_id") != bundle.get("task_id")
        ):
            raise ValueError("bundle identity changed after verification")

        file_digests = bundle.get("file_sha256")
        required_filenames = set(BUNDLE_FILES.values())
        supported_filenames = required_filenames | set(BUNDLE_OPTIONAL_FILES.values())
        if (
            type(file_digests) is not dict
            or not required_filenames.issubset(set(file_digests))
            or not set(file_digests).issubset(supported_filenames)
            or manifest.get("files") != file_digests
        ):
            raise ValueError("verified file digest set does not match the bundle manifest")
        for filename, expected in file_digests.items():
            if type(expected) is not str or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
                raise ValueError(f"verified digest for {filename} is malformed")
            raw = _read_bundle_member_at(directory_fd, filename)
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError(f"bundle member changed after verification: {filename}")
    finally:
        os.close(directory_fd)

    timestamp = issued_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if type(timestamp) is not str:
        raise ValueError("issued_at must be a timezone-aware ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError("issued_at must be a timezone-aware ISO-8601 string") from None

    payload = {
        "schema": RECEIPT_SCHEMA,
        "algorithm": "Ed25519",
        "verifier_key_id": verifier_key_id,
        "run_id": bundle["run_id"],
        "task_id": bundle["task_id"],
        "bundle_manifest_sha256": bundle["manifest_file_sha256"],
        "evidence_file_sha256": bundle["file_sha256"],
        "verification_report_sha256": hashlib.sha256(_canonical_json_bytes(report)).hexdigest(),
        "strict_success": report.get("strict_success") is True,
        "trace_signature_verified": report.get("trace_signature_verified") is True,
        "trace_signing_key_id": report.get("trace_signature_key_id"),
        "evaluator_schema_version": report.get("schema_version"),
        "issued_at": timestamp,
    }
    private_key = _load_private_key(verifier_private_key_pem)
    receipt = dict(payload)
    receipt["signature"] = base64.b64encode(private_key.sign(_canonical_json_bytes(payload))).decode("ascii")
    return receipt


def verify_verification_receipt(
    receipt: Any,
    *,
    trusted_verifier_public_keys: dict[str, str | bytes],
    expected_run_id: str,
    expected_bundle_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify a signed verifier receipt using independently pinned node keys."""
    errors: list[str] = []
    result: dict[str, Any] = {
        "verified": False, "errors": errors, "verifier_key_id": None, "run_id": None,
    }
    if type(receipt) is not dict or set(receipt) != _RECEIPT_PAYLOAD_FIELDS | {"signature"}:
        errors.append("verification receipt has missing or unsupported fields")
        return result
    if receipt.get("schema") != RECEIPT_SCHEMA or receipt.get("algorithm") != "Ed25519":
        errors.append("verification receipt schema or algorithm is unsupported")

    key_id = receipt.get("verifier_key_id")
    run_id = receipt.get("run_id")
    result.update({"verifier_key_id": key_id, "run_id": run_id})
    if type(key_id) is not str or _VERIFIER_KEY_ID_RE.fullmatch(key_id) is None:
        errors.append("verification receipt verifier_key_id is malformed")
    if type(expected_run_id) is not str or not expected_run_id or run_id != expected_run_id:
        errors.append("verification receipt run_id does not match independently supplied expected_run_id")
    manifest_digest = receipt.get("bundle_manifest_sha256")
    if type(manifest_digest) is not str or re.fullmatch(r"[0-9a-f]{64}", manifest_digest) is None:
        errors.append("bundle_manifest_sha256 must be lowercase 64-character SHA-256")
    elif expected_bundle_manifest_sha256 is not None and manifest_digest != expected_bundle_manifest_sha256:
        errors.append("verification receipt is for a different evidence bundle")

    file_digests = receipt.get("evidence_file_sha256")
    required_file_digests = set(BUNDLE_FILES.values())
    supported_file_digests = required_file_digests | set(BUNDLE_OPTIONAL_FILES.values())
    if (
        type(file_digests) is not dict
        or not required_file_digests.issubset(set(file_digests))
        or not set(file_digests).issubset(supported_file_digests)
    ):
        errors.append(
            "evidence_file_sha256 must contain the five required bundle file digests "
            "and only supported optional members"
        )
    elif any(type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in file_digests.values()):
        errors.append("evidence file digests must be lowercase 64-character SHA-256 values")

    for field in ("task_id", "verification_report_sha256", "evaluator_schema_version", "issued_at", "signature"):
        if type(receipt.get(field)) is not str or not receipt[field]:
            errors.append(f"verification receipt {field} must be a non-empty string")
    if re.fullmatch(r"[0-9a-f]{64}", receipt.get("verification_report_sha256", "")) is None:
        errors.append("verification_report_sha256 must be lowercase 64-character SHA-256")
    if type(receipt.get("strict_success")) is not bool or type(receipt.get("trace_signature_verified")) is not bool:
        errors.append("verification receipt result fields must be booleans")
    if receipt.get("trace_signing_key_id") is not None and type(receipt.get("trace_signing_key_id")) is not str:
        errors.append("trace_signing_key_id must be a string or null")
    try:
        issued_at = receipt.get("issued_at")
        parsed = datetime.fromisoformat(issued_at.replace("Z", "+00:00")) if type(issued_at) is str else None
        if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        errors.append("issued_at must be timezone-aware ISO-8601")
    if type(trusted_verifier_public_keys) is not dict or key_id not in trusted_verifier_public_keys:
        errors.append("verifier_key_id is not present in trusted_verifier_public_keys")
    if errors:
        return result

    try:
        from cryptography.exceptions import InvalidSignature
        signature = base64.b64decode(receipt["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError("Ed25519 signatures must decode to exactly 64 bytes")
        public_key = _load_public_key(trusted_verifier_public_keys[key_id])
        payload = {field: receipt[field] for field in _RECEIPT_PAYLOAD_FIELDS}
        public_key.verify(signature, _canonical_json_bytes(payload))
    except (ImportError, RuntimeError) as exc:
        errors.append(str(exc))
        return result
    except InvalidSignature:
        errors.append("verification receipt signature is invalid")
        return result
    except (ValueError, TypeError) as exc:
        errors.append(f"verification receipt could not be verified: {exc}")
        return result

    result["verified"] = True
    result["strict_success"] = receipt["strict_success"]
    result["bundle_manifest_sha256"] = receipt["bundle_manifest_sha256"]
    result["issued_at"] = receipt["issued_at"]
    return result


def verify_receipt_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ghostcap-verify-receipt",
        description="Verify a signed GHOSTCAP verifier receipt.",
    )
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument(
        "--trusted-verifier-public-key", action="append", default=[], metavar="KEY_ID=PEM_PATH",
    )
    parser.add_argument("--expected-bundle-manifest-sha256")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        keys: dict[str, bytes] = {}
        for spec in args.trusted_verifier_public_key:
            if "=" not in spec:
                raise ValueError("--trusted-verifier-public-key must use KEY_ID=PEM_PATH")
            key_id, raw_path = spec.split("=", 1)
            if not key_id or not raw_path or key_id in keys:
                raise ValueError("--trusted-verifier-public-key has an empty or duplicate key ID/path")
            key_path = Path(raw_path)
            if key_path.stat().st_size > 64 * 1024:
                raise ValueError(f"{key_path}: public key exceeds 64 KiB")
            keys[key_id] = key_path.read_bytes()
        if not keys:
            raise ValueError("at least one independently trusted --trusted-verifier-public-key is required")
        protected_receipt_inputs = {args.receipt.resolve()}
        protected_receipt_inputs.update(
            Path(spec.split("=", 1)[1]).resolve()
            for spec in args.trusted_verifier_public_key if "=" in spec
        )
        if args.out is not None and args.out.resolve() in protected_receipt_inputs:
            raise ValueError("--out must not overwrite the receipt or a trusted public key")
        receipt = _read_json(args.receipt)
        result = verify_verification_receipt(
            receipt,
            trusted_verifier_public_keys=keys,
            expected_run_id=args.expected_run_id,
            expected_bundle_manifest_sha256=args.expected_bundle_manifest_sha256,
        )
        rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
        return 0 if result["verified"] else 1
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError) as exc:
        print(f"ghostcap-verify-receipt: {exc}", file=sys.stderr)
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        keys: dict[str, bytes] = {}
        for spec in args.trusted_public_key:
            if "=" not in spec:
                raise ValueError("--trusted-public-key must use KEY_ID=PEM_PATH")
            key_id, raw_path = spec.split("=", 1)
            if not key_id or not raw_path or key_id in keys:
                raise ValueError("--trusted-public-key has an empty or duplicate key ID/path")
            key_path = Path(raw_path)
            if key_path.stat().st_size > 64 * 1024:
                raise ValueError(f"{key_path}: public key exceeds 64 KiB")
            keys[key_id] = key_path.read_bytes()
        if not keys:
            raise ValueError("at least one independently trusted --trusted-public-key is required")
        action_trust_configured = bool(
            args.trusted_action_public_key or args.trusted_action_source
        )
        action_assurance_configured = (
            args.required_actions is not None
            or args.action_receipts is not None
            or args.backend_policy is not None
            or action_trust_configured
        )
        action_policy = None
        required_actions = None
        action_receipts = None
        trusted_action_keys: dict[str, dict[str, bytes]] = {}
        trusted_action_sources: dict[str, set[str]] = {}
        action_input_paths: set[Path] = set()
        if action_assurance_configured:
            if args.backend_policy is None:
                raise ValueError("--backend-policy is required for action receipt assurance")
            for action_path in (args.required_actions, args.action_receipts, args.backend_policy):
                if action_path is not None and (action_path.is_symlink() or not action_path.is_file()):
                    raise ValueError("action assurance input files must be regular non-symlink files")
            if not args.trusted_action_public_key or not args.trusted_action_source:
                raise ValueError(
                    "action assurance requires at least one --trusted-action-public-key and --trusted-action-source"
                )
            from .action_gateway import BackendRefundPolicy
            from .action_receipt_assurance import attach_action_receipt_assurance

            policy_raw = _read_json(args.backend_policy)
            if type(policy_raw) is not dict or set(policy_raw) != {
                "policy_id", "policy_version", "contract_sha256",
                "allowed_principal_ids", "allowed_resource_ids",
                "allowed_action_ids", "currency", "max_refund_minor",
            }:
                raise ValueError("backend policy file has missing or unsupported fields")
            action_policy = BackendRefundPolicy(**policy_raw)
            if args.required_actions is not None:
                required_actions = _read_json(args.required_actions)
                if type(required_actions) is not list:
                    raise ValueError("--required-actions must contain a JSON list")

            for spec in args.trusted_action_public_key:
                parts = spec.split("=", 2)
                if len(parts) != 3 or any(not part for part in parts):
                    raise ValueError("--trusted-action-public-key must use ISSUER_ID=KEY_ID=PEM_PATH")
                issuer_id, key_id, raw_path = parts
                issuer_keys = trusted_action_keys.setdefault(issuer_id, {})
                if key_id in issuer_keys:
                    raise ValueError("duplicate trusted action issuer/key pair")
                key_path = Path(raw_path)
                if key_path.is_symlink() or not key_path.is_file():
                    raise ValueError("trusted action public key must be a regular non-symlink file")
                if key_path.stat().st_size > 64 * 1024:
                    raise ValueError(f"{key_path}: trusted action public key exceeds 64 KiB")
                issuer_keys[key_id] = key_path.read_bytes()
                action_input_paths.add(key_path.resolve())

            for spec in args.trusted_action_source:
                if "=" not in spec:
                    raise ValueError("--trusted-action-source must use ISSUER_ID=SOURCE_SYSTEM")
                issuer_id, source_system = spec.split("=", 1)
                if not issuer_id or not source_system:
                    raise ValueError("--trusted-action-source has an empty issuer or source system")
                trusted_action_sources.setdefault(issuer_id, set()).add(source_system)

            if not trusted_action_keys or not trusted_action_sources:
                raise ValueError("action issuer keys and source trust must be non-empty")
            action_input_paths.update(
                Path(item).resolve()
                for item in (args.required_actions, args.action_receipts, args.backend_policy)
                if item is not None
            )

        receipt_options = (args.verifier_key_id, args.verifier_private_key)
        if args.receipt_out is not None:
            if not all(receipt_options):
                raise ValueError("--receipt-out requires both --verifier-key-id and --verifier-private-key")
        elif any(receipt_options):
            raise ValueError("--verifier-key-id and --verifier-private-key require --receipt-out")

        bundle_root = args.bundle.resolve(strict=True)
        protected_inputs = {
            (bundle_root / "manifest.json").resolve(),
            *((bundle_root / filename).resolve() for filename in BUNDLE_FILES.values()),
            *((bundle_root / filename).resolve() for filename in BUNDLE_OPTIONAL_FILES.values()),
        }
        protected_inputs.update(
            Path(spec.split("=", 1)[1]).resolve()
            for spec in args.trusted_public_key if "=" in spec
        )
        if args.verifier_private_key is not None:
            protected_inputs.add(args.verifier_private_key.resolve())
        protected_inputs.update(action_input_paths)
        output_paths = [path.resolve() for path in (args.out, args.receipt_out) if path is not None]
        if len(output_paths) != len(set(output_paths)):
            raise ValueError("--out and --receipt-out must be different paths")
        if any(path in protected_inputs for path in output_paths):
            raise ValueError("output paths must not overwrite evidence inputs or signing/trusted keys")

        report = verify_bundle(
            args.bundle, expected_run_id=args.expected_run_id, trusted_public_keys=keys,
        )

        bundle_contract_path = bundle_root / BUNDLE_FILES["contract"]
        bundle_trace_path = bundle_root / BUNDLE_FILES["trace"]
        expected_contract_file_sha256 = report["offline_bundle"]["file_sha256"]["contract.json"]
        expected_trace_file_sha256 = report["offline_bundle"]["file_sha256"]["trace.json"]
        if _sha256(bundle_contract_path) != expected_contract_file_sha256:
            raise ValueError("bundle contract changed after task verification")
        if _sha256(bundle_trace_path) != expected_trace_file_sha256:
            raise ValueError("bundle trace changed after task verification")
        bundle_contract = _read_json(bundle_contract_path)
        captured_trace = _read_json(bundle_trace_path)
        contract_actions = bundle_contract.get("required_backend_actions", [])
        if contract_actions and not action_assurance_configured:
            raise ValueError(
                "the task contract declares required_backend_actions; action receipts, backend policy, "
                "trusted action public key and trusted action source are required"
            )
        if action_assurance_configured:
            from .action_receipt_assurance import build_required_actions_from_contract
            if contract_actions:
                if args.required_actions is not None:
                    raise ValueError(
                        "do not pass --required-actions when the contract declares required_backend_actions"
                    )
                required_actions = build_required_actions_from_contract(
                    bundle_contract,
                    captured_trace,
                    expected_run_id=args.expected_run_id,
                )
            elif required_actions is None:
                raise ValueError(
                    "this bundle has no contract-declared required_backend_actions; "
                    "supply --required-actions for legacy external obligations"
                )

            if args.action_receipts is not None:
                action_receipts = _read_json(args.action_receipts)
                action_input_paths.add(args.action_receipts.resolve())
            elif report["offline_bundle"]["file_sha256"].get("action_receipts.json"):
                action_receipts_path = bundle_root / "action_receipts.json"
                if _sha256(action_receipts_path) != report["offline_bundle"]["file_sha256"]["action_receipts.json"]:
                    raise ValueError("bundle action receipts changed after task verification")
                action_receipts = _read_json(action_receipts_path)
            else:
                raise ValueError(
                    "action receipt assurance requires receipts embedded in the capture bundle "
                    "or an explicit --action-receipts file"
                )
            if type(action_receipts) is not list:
                raise ValueError("action receipts must contain a JSON list")

            report = attach_action_receipt_assurance(
                report,
                captured_trace=captured_trace,
                required_actions=required_actions,
                receipt_packages=action_receipts,
                expected_run_id=args.expected_run_id,
                expected_task_id=report["offline_bundle"]["task_id"],
                expected_contract_sha256=contract_sha256(bundle_contract),
                expected_policy=action_policy,
                trusted_issuer_public_keys=trusted_action_keys,
                trusted_source_systems=trusted_action_sources,
            )
        if args.receipt_out is not None:
            private_path = args.verifier_private_key
            if private_path.stat().st_size > 64 * 1024:
                raise ValueError("verifier private key exceeds 64 KiB")
            receipt = create_verification_receipt(
                args.bundle, report,
                verifier_key_id=args.verifier_key_id,
                verifier_private_key_pem=private_path.read_bytes(),
            )
            args.receipt_out.parent.mkdir(parents=True, exist_ok=True)
            args.receipt_out.write_text(
                json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8",
            )
        rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError) as exc:
        print(f"ghostcap-verify-bundle: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print(rendered, end="")
    successful = report["strict_success"] is True
    if "action_receipt_assurance" in report:
        successful = successful and report["action_receipt_assurance"].get("execution_assured") is True
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
