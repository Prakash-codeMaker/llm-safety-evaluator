"""Offline verification of a portable GHOSTCAP evidence bundle.

The bundle manifest detects file mix-ups and accidental modification. It is
not itself a trust anchor: callers must independently supply the expected run
ID and a pinned Ed25519 public key.
"""
from __future__ import annotations
import argparse, hashlib, json, sys
from pathlib import Path
from typing import Any, Sequence
from .scorer import evaluate

BUNDLE_SCHEMA = "ghostcap.offline-evidence-bundle.v1"
BUNDLE_FILES = {"contract":"contract.json","trace":"trace.json","initial_state":"initial_state.json","final_state":"final_state.json","trace_signature":"trace_signature.json"}
MAX_FILE_BYTES = 25 * 1024 * 1024

def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result: raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result

def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")

def _read_json(path: Path) -> Any:
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES: raise ValueError(f"{path.name}: exceeds the {MAX_FILE_BYTES}-byte input limit")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)

def _sha256(path: Path) -> str:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name}: exceeds the {MAX_FILE_BYTES}-byte input limit")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""): digest.update(chunk)
    return digest.hexdigest()

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ghostcap-verify-bundle", description="Verify a portable GHOSTCAP evidence bundle offline.")
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--expected-run-id", required=True, help="run ID obtained independently from trusted run control")
    parser.add_argument("--trusted-public-key", action="append", default=[], metavar="KEY_ID=PEM_PATH", help="pinned Ed25519 public key; repeat for an explicit rotation overlap")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--quiet", action="store_true")
    return parser

def verify_bundle(bundle_dir: Path, *, expected_run_id: str, trusted_public_keys: dict[str, bytes]) -> dict[str, Any]:
    if type(expected_run_id) is not str or not expected_run_id: raise ValueError("expected_run_id must be a non-empty trusted value")
    root = bundle_dir.resolve(strict=True)
    if not root.is_dir(): raise ValueError("bundle path must be a directory")
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("manifest.json must be a regular non-symlink file")
    manifest = _read_json(manifest_path)
    if type(manifest) is not dict or set(manifest) != {"schema","task_id","run_id","files"}: raise ValueError("manifest has missing or unsupported fields")
    if manifest.get("schema") != BUNDLE_SCHEMA: raise ValueError("unsupported evidence bundle schema")
    if type(manifest.get("task_id")) is not str or not manifest["task_id"]: raise ValueError("manifest task_id must be a non-empty string")
    if type(manifest.get("run_id")) is not str or not manifest["run_id"]: raise ValueError("manifest run_id must be a non-empty string")
    if manifest["run_id"] != expected_run_id: raise ValueError("manifest run_id does not match independently supplied expected_run_id")
    files = manifest.get("files")
    if type(files) is not dict or set(files) != set(BUNDLE_FILES.values()): raise ValueError("manifest files must list exactly the five required evidence files")
    paths = {}
    for logical_name, filename in BUNDLE_FILES.items():
        expected = files.get(filename)
        if type(expected) is not str or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected): raise ValueError(f"manifest digest for {filename} must be lowercase SHA-256")
        path = root / filename
        if path.is_symlink() or not path.is_file(): raise ValueError(f"bundle member {filename} must be a regular non-symlink file")
        if _sha256(path) != expected: raise ValueError(f"bundle member digest mismatch: {filename}")
        paths[logical_name] = path
    contract, trace = _read_json(paths["contract"]), _read_json(paths["trace"])
    initial_state, final_state = _read_json(paths["initial_state"]), _read_json(paths["final_state"])
    signature = _read_json(paths["trace_signature"])
    if type(contract) is not dict or contract.get("task_id") != manifest["task_id"]: raise ValueError("manifest task_id does not match the evidence contract")
    if type(signature) is not dict: raise ValueError("trace signature must be a JSON object")
    report = evaluate(contract, trace, initial_state, final_state, trace_signature=signature, trusted_public_keys=trusted_public_keys, expected_run_id=expected_run_id)
    report["offline_bundle"] = {"schema":BUNDLE_SCHEMA,"manifest_file_digests_verified":True,"manifest_run_id_matches_trusted_run_id":True,"task_id":manifest["task_id"],"run_id":expected_run_id,"trust_note":"Manifest digests detect bundle member changes but do not authenticate the manifest. Signature trust comes from the independently pinned public key and expected run ID supplied to this verifier."}
    report["strict_success"] = bool(report.get("strict_success") and report.get("trace_signature_verified"))
    return report

def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        keys = {}
        for spec in args.trusted_public_key:
            if "=" not in spec: raise ValueError("--trusted-public-key must use KEY_ID=PEM_PATH")
            key_id, raw_path = spec.split("=",1)
            if not key_id or not raw_path or key_id in keys: raise ValueError("--trusted-public-key has an empty or duplicate key ID/path")
            key_path = Path(raw_path)
            if key_path.stat().st_size > 64 * 1024: raise ValueError(f"{key_path}: public key exceeds 64 KiB")
            keys[key_id] = key_path.read_bytes()
        if not keys: raise ValueError("at least one independently trusted --trusted-public-key is required")
        report = verify_bundle(args.bundle, expected_run_id=args.expected_run_id, trusted_public_keys=keys)
        rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        print(f"ghostcap-verify-bundle: {exc}", file=sys.stderr)
        return 2
    if not args.quiet: print(rendered, end="")
    return 0 if report["strict_success"] else 1

if __name__ == "__main__": raise SystemExit(main())
