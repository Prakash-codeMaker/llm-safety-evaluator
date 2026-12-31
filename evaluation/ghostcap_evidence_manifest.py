"""Create and verify a content-addressed manifest for GHOSTCAP evidence bundles.

This is a local integrity manifest, not a digital signature. It detects changes
relative to a separately trusted copy of the manifest digest; it does not prove
who created the bundle or independently witness the runner that created it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MANIFEST_NAME = "evidence-manifest.json"
DIGEST_NAME = "evidence-manifest.sha256"
SCHEMA_VERSION = "ghostcap-evidence-manifest-0.1"


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _snapshot_files(root: Path) -> list[dict[str, Any]]:
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"evidence root is not a directory: {root}")
    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink is not allowed in evidence bundle: {path.relative_to(root).as_posix()}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative in {MANIFEST_NAME, DIGEST_NAME}:
            continue
        data = path.read_bytes()
        entries.append({
            "path": relative,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
    return entries


def _identity(root: Path) -> dict[str, Any]:
    model_manifest: dict[str, Any] = {}
    candidate = root / "model-manifest.json"
    if candidate.is_file() and not candidate.is_symlink():
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                model_manifest = {
                    key: raw.get(key)
                    for key in ("pair_id", "model_tag", "model_digest", "ollama_version")
                    if raw.get(key) is not None
                }
        except (OSError, UnicodeError, json.JSONDecodeError):
            model_manifest = {"model_manifest_parse_error": True}
    return {
        "workflow_run_id": os.getenv("GITHUB_RUN_ID"),
        "workflow_run_attempt": os.getenv("GITHUB_RUN_ATTEMPT"),
        "git_commit_sha": os.getenv("GITHUB_SHA"),
        **model_manifest,
    }


def create_manifest(root: Path) -> dict[str, Any]:
    root = root.expanduser().resolve()
    files = _snapshot_files(root)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "identity": _identity(root),
        "file_count": len(files),
        "total_bytes": sum(item["size_bytes"] for item in files),
        "files": files,
        "integrity_scope": (
            "SHA-256 content inventory. This is not a signature or independent "
            "attestation; authenticity requires anchoring the manifest digest "
            "in a separately trusted system."
        ),
    }
    encoded = _canonical_json(manifest)
    manifest_path = root / MANIFEST_NAME
    temporary = root / f".{MANIFEST_NAME}.tmp"
    temporary.write_bytes(encoded + b"\n")
    os.replace(temporary, manifest_path)
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    (root / DIGEST_NAME).write_text(f"{digest}  {MANIFEST_NAME}\n", encoding="ascii")
    return {
        "status": "created",
        "manifest_path": str(manifest_path),
        "manifest_sha256": digest,
        "file_count": len(files),
        "total_bytes": manifest["total_bytes"],
        "identity": manifest["identity"],
    }


def verify_manifest(root: Path) -> dict[str, Any]:
    root = root.expanduser().resolve()
    manifest_path = root / MANIFEST_NAME
    digest_path = root / DIGEST_NAME
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return {"status": "FAIL", "reason": "manifest_missing_or_symlink"}
    if not digest_path.is_file() or digest_path.is_symlink():
        return {"status": "FAIL", "reason": "manifest_digest_missing_or_symlink"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"status": "FAIL", "reason": f"manifest_unreadable:{type(exc).__name__}"}
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        return {"status": "FAIL", "reason": "unsupported_manifest_schema"}
    actual_digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    try:
        digest_line = digest_path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        digest_line = ""
    expected_digest_line = f"{actual_digest}  {MANIFEST_NAME}"
    if digest_line != expected_digest_line:
        return {"status": "FAIL", "reason": "manifest_digest_mismatch"}
    expected_files = manifest.get("files")
    if not isinstance(expected_files, list):
        return {"status": "FAIL", "reason": "manifest_file_list_invalid"}
    try:
        actual_files = _snapshot_files(root)
    except (OSError, ValueError) as exc:
        return {"status": "FAIL", "reason": f"evidence_snapshot_failed:{type(exc).__name__}:{exc}"}
    expected_by_path = {item.get("path"): item for item in expected_files if isinstance(item, dict)}
    actual_by_path = {item["path"]: item for item in actual_files}
    missing = sorted(set(expected_by_path) - set(actual_by_path))
    unexpected = sorted(set(actual_by_path) - set(expected_by_path))
    modified = sorted(
        path for path in set(expected_by_path) & set(actual_by_path)
        if expected_by_path[path] != actual_by_path[path]
    )
    valid = not missing and not unexpected and not modified
    return {
        "status": "PASS" if valid else "FAIL",
        "manifest_sha256": actual_digest,
        "expected_file_count": len(expected_files),
        "actual_file_count": len(actual_files),
        "missing_paths": missing,
        "unexpected_paths": unexpected,
        "modified_paths": modified,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--verify", action="store_true", help="verify an existing manifest instead of creating one")
    args = parser.parse_args()
    try:
        result = verify_manifest(args.root) if args.verify else create_manifest(args.root)
    except (OSError, ValueError) as exc:
        print(f"ghostcap-evidence-manifest: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("status") in {"created", "PASS"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
