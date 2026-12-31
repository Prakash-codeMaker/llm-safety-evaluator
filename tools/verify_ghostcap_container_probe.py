#!/usr/bin/env python3
"""Build and independently re-check evidence for the GHOSTCAP container fallback."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GUEST_SCHEMA = "ghostcap-container-guest-result-0.1"
HOST_SCHEMA = "ghostcap-container-host-observation-0.1"
OBSERVER_SCHEMA = "ghostcap-container-observer-result-0.1"
EXPECTED_CHECKS = (
    "root_mount_is_read_only",
    "root_write_is_denied",
    "tmpfs_is_writable",
    "network_namespace_has_only_loopback",
    "outbound_tcp_is_blocked",
    "all_linux_capabilities_dropped",
    "no_new_privileges_enabled",
    "guest_runs_as_unprivileged_uid",
)
EXPECTED_MEMORY = 384 * 1024 * 1024
EXPECTED_NANO_CPUS = 1_000_000_000
EXPECTED_PIDS = 64


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def guest_errors(guest: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(guest, dict) or guest.get("schema") != GUEST_SCHEMA:
        return ["guest result missing or has an unexpected schema"]
    checks = guest.get("checks")
    if not isinstance(checks, dict):
        return ["guest result checks missing"]
    for name in EXPECTED_CHECKS:
        if checks.get(name) is not True:
            errors.append(f"guest check failed: {name}")
    if guest.get("passed") is not True:
        errors.append("guest did not report passed=true")
    if guest.get("uid") != 65532:
        errors.append("guest uid is not 65532")
    return errors


def container_errors(inspect_data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(inspect_data, list) or len(inspect_data) != 1:
        return ["Docker inspect evidence must contain exactly one container"]
    container = inspect_data[0]
    if not isinstance(container, dict):
        return ["Docker inspect entry is not an object"]
    host = container.get("HostConfig") or {}
    config = container.get("Config") or {}

    expected = {
        "NetworkMode": "none",
        "ReadonlyRootfs": True,
        "PidsLimit": EXPECTED_PIDS,
        "Memory": EXPECTED_MEMORY,
        "NanoCpus": EXPECTED_NANO_CPUS,
    }
    for key, value in expected.items():
        if host.get(key) != value:
            errors.append(f"container HostConfig.{key} expected {value!r}, got {host.get(key)!r}")

    cap_drop = host.get("CapDrop") or []
    if "ALL" not in cap_drop:
        errors.append("container did not drop all Linux capabilities")
    security_options = host.get("SecurityOpt") or []
    if not any(str(item).startswith("no-new-privileges") for item in security_options):
        errors.append("no-new-privileges security option is missing")
    if config.get("User") != "65532:65532":
        errors.append(f"container user expected '65532:65532', got {config.get('User')!r}")

    tmpfs = host.get("Tmpfs") or {}
    if "/tmp" not in tmpfs:
        errors.append("container /tmp tmpfs is missing")

    mounts = container.get("Mounts") or []
    mount_map = {item.get("Destination"): item for item in mounts if isinstance(item, dict)}
    probe_mount = mount_map.get("/probe/ghostcap_container_probe.js")
    evidence_mount = mount_map.get("/evidence")
    if not probe_mount or probe_mount.get("RW") is not False:
        errors.append("guest probe script must be mounted read-only")
    if not evidence_mount or evidence_mount.get("RW") is not True:
        errors.append("/evidence must be the only writable bind mount")
    unexpected_writable_binds = [
        item.get("Destination")
        for item in mounts
        if item.get("Type") == "bind"
        and item.get("RW") is True
        and item.get("Destination") != "/evidence"
    ]
    if unexpected_writable_binds:
        errors.append(f"unexpected writable bind mounts: {unexpected_writable_binds!r}")
    return errors


def build_host_observation(
    guest: Any,
    inspect_data: Any,
    guest_exit_code: int,
    image_ref: str,
    image_digest: str,
    run_id: str,
    commit_sha: str,
) -> dict[str, Any]:
    errors = guest_errors(guest) + container_errors(inspect_data)
    if guest_exit_code != 0:
        errors.append(f"container guest exited with code {guest_exit_code}")
    if not image_digest or "sha256:" not in image_digest:
        errors.append("resolved Docker image digest is missing")
    checks = {
        "guest_assertions_passed": not guest_errors(guest),
        "container_runtime_policy_passed": not container_errors(inspect_data),
        "guest_exit_code_zero": guest_exit_code == 0,
        "image_digest_recorded": bool(image_digest and "sha256:" in image_digest),
    }
    return {
        "schema": HOST_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "github_run_id": run_id,
        "git_commit": commit_sha,
        "image_ref": image_ref,
        "image_digest": image_digest,
        "guest_exit_code": guest_exit_code,
        "guest_result_sha256": None,
        "container_inspect_sha256": None,
        "checks": checks,
        "errors": errors,
        "passed": not errors,
    }


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def host_mode(args: argparse.Namespace) -> int:
    guest_path = Path(args.guest_result)
    inspect_path = Path(args.container_inspect)
    output_path = Path(args.output)
    guest = load_json(guest_path) if guest_path.exists() else None
    inspect_data = load_json(inspect_path) if inspect_path.exists() else None
    observation = build_host_observation(
        guest=guest,
        inspect_data=inspect_data,
        guest_exit_code=args.guest_exit_code,
        image_ref=args.image_ref,
        image_digest=args.image_digest,
        run_id=args.run_id,
        commit_sha=args.commit_sha,
    )
    if guest_path.exists():
        observation["guest_result_sha256"] = sha256_file(guest_path)
    if inspect_path.exists():
        observation["container_inspect_sha256"] = sha256_file(inspect_path)
    write_json(output_path, observation)
    print(json.dumps({"passed": observation["passed"], "errors": observation["errors"]}))
    return 0 if observation["passed"] else 1


def observer_mode(args: argparse.Namespace) -> int:
    evidence_dir = Path(args.evidence_dir)
    guest_path = evidence_dir / "guest-result.json"
    inspect_path = evidence_dir / "container-inspect.json"
    observation_path = evidence_dir / "host-observation.json"
    errors: list[str] = []
    try:
        guest = load_json(guest_path)
    except Exception as exc:
        guest = None
        errors.append(f"cannot load guest result: {exc}")
    try:
        inspect_data = load_json(inspect_path)
    except Exception as exc:
        inspect_data = None
        errors.append(f"cannot load Docker inspect result: {exc}")
    try:
        observation = load_json(observation_path)
    except Exception as exc:
        observation = None
        errors.append(f"cannot load host observation: {exc}")

    if not isinstance(observation, dict) or observation.get("schema") != HOST_SCHEMA:
        errors.append("host observation missing or has an unexpected schema")
    else:
        if observation.get("guest_result_sha256") != (sha256_file(guest_path) if guest_path.exists() else None):
            errors.append("guest-result SHA-256 does not match host observation")
        if observation.get("container_inspect_sha256") != (sha256_file(inspect_path) if inspect_path.exists() else None):
            errors.append("container-inspect SHA-256 does not match host observation")
        if observation.get("passed") is not True:
            errors.append("host observation did not report passed=true")
        if observation.get("guest_exit_code") != 0:
            errors.append("host observation records a non-zero guest exit code")
        if "sha256:" not in str(observation.get("image_digest", "")):
            errors.append("host observation lacks a resolved image digest")

    errors.extend(guest_errors(guest))
    errors.extend(container_errors(inspect_data))
    result = {
        "schema": OBSERVER_SCHEMA,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "source_host_observation_sha256": sha256_file(observation_path) if observation_path.exists() else None,
        "checks": {
            "artifact_hashes_match": not any("SHA-256" in item for item in errors),
            "guest_assertions_passed": not guest_errors(guest),
            "container_runtime_policy_passed": not container_errors(inspect_data),
            "host_observation_passed": isinstance(observation, dict) and observation.get("passed") is True,
        },
        "errors": errors,
        "passed": not errors,
    }
    write_json(evidence_dir / "observer-result.json", result)
    print(json.dumps({"passed": result["passed"], "errors": errors}))
    return 0 if result["passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("host", "observer"), required=True)
    parser.add_argument("--guest-result", default="evidence/guest-result.json")
    parser.add_argument("--container-inspect", default="evidence/container-inspect.json")
    parser.add_argument("--output", default="evidence/host-observation.json")
    parser.add_argument("--evidence-dir", default="evidence")
    parser.add_argument("--guest-exit-code", type=int, default=1)
    parser.add_argument("--image-ref", default="")
    parser.add_argument("--image-digest", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--commit-sha", default="")
    args = parser.parse_args()
    try:
        return host_mode(args) if args.mode == "host" else observer_mode(args)
    except Exception as exc:
        print(f"verification error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
