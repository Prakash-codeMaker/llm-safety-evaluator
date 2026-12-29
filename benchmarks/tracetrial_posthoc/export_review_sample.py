#!/usr/bin/env python3
"""Export a small score-free review packet from already ingested TraceTrial runs."""
from __future__ import annotations
import argparse
import json
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any
from prepare_slice import AuditError, read_json, safe_relative, sha256_file

DEFAULT_SAMPLE_MODEL = "gpt5.6-sol"

def _resolve_run_dir(*, output_dir: Path, record: dict[str, Any], archive_order: dict[str, int]) -> Path:
    archive, digest = record.get("archive"), record.get("archive_sha256")
    if not isinstance(archive, str) or not isinstance(digest, str) or len(digest) != 64:
        raise AuditError("run record is missing archive identity or verified SHA-256")
    if archive not in archive_order:
        raise AuditError(f"archive missing from verified archive map: {archive}")
    number = archive_order[archive]
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", PurePosixPath(archive).name)
    root = output_dir / "extracted" / f"{number:02d}-{safe_name}-{digest[:10]}"
    relative = safe_relative(record.get("path_in_archive"), "path_in_archive")
    run_dir = root.joinpath(*relative.parts)
    try:
        resolved = run_dir.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise AuditError(f"selected run directory missing or outside archive root: {run_dir}") from exc
    if not resolved.is_dir():
        raise AuditError(f"selected run path is not a directory: {resolved}")
    return resolved

def _copy_file(*, run_dir: Path, value: object, destination: Path, label: str,
               copied: list[dict[str, Any]], missing: list[str], packet_root: Path) -> None:
    if not isinstance(value, str) or not value:
        missing.append(label)
        return
    relative = safe_relative(value, label)
    source = run_dir.joinpath(*relative.parts)
    try:
        resolved = source.resolve(strict=True)
        resolved.relative_to(run_dir.resolve(strict=True))
    except (OSError, ValueError):
        missing.append(label)
        return
    if not resolved.is_file() or resolved.is_symlink():
        missing.append(label)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(resolved, destination)
    copied.append({
        "label": label,
        "path": destination.relative_to(packet_root).as_posix(),
        "bytes": destination.stat().st_size,
        "sha256": sha256_file(destination),
    })

def _inspect_native_archive_path(run_dir: Path, value: object) -> dict[str, str]:
    label = "native_session_archive"
    try:
        relative = safe_relative(value, label)
    except AuditError:
        return {"path_status": "invalid_or_unsafe_relative_path"}
    candidate = run_dir.joinpath(*relative.parts)
    # Reject symlinks at any point in the referenced path, even when their
    # current target happens to remain inside the run directory.
    current = run_dir
    for part in relative.parts:
        current = current / part
        try:
            if current.is_symlink():
                return {"path_status": "symlink_component"}
        except OSError:
            return {"path_status": "path_inspection_error"}
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        return {"path_status": "referenced_path_not_found"}
    except OSError:
        return {"path_status": "path_resolution_error"}
    try:
        resolved.relative_to(run_dir.resolve(strict=True))
    except (OSError, ValueError):
        return {"path_status": "resolved_outside_run"}
    if not resolved.is_file():
        return {"path_status": "not_a_regular_file"}
    return {"path_status": "exportable_regular_file"}


def export_review_sample(*, manifest_path: Path, output_dir: Path,
                         sample_model: str = DEFAULT_SAMPLE_MODEL,
                         sample_dir_name: str = "review_sample") -> dict[str, Any]:
    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("run_audits"), list):
        raise AuditError("posthoc ingest manifest is malformed")
    if manifest.get("status") != "archives_verified_and_lineage_inventoried_not_rescored":
        raise AuditError("input manifest is not a completed verified ingest")
    archive_names = sorted(manifest.get("verified_archive_hashes", {}))
    archive_order = {name: i for i, name in enumerate(archive_names, start=1)}
    records = [
        row for row in manifest["run_audits"]
        if isinstance(row, dict) and isinstance(row.get("identity"), dict)
        and row["identity"].get("model") == sample_model
    ]
    if not records:
        raise AuditError(f"sample model alias has no selected rows: {sample_model}")
    records.sort(key=lambda row: (row["identity"].get("task_id", ""),
                                  row["identity"].get("harness", "")))
    sample_dir = safe_relative(sample_dir_name, "sample_dir_name")
    if len(sample_dir.parts) != 1:
        raise AuditError("sample_dir_name must be one safe path component")
    review_root = output_dir / sample_dir.parts[0]
    if review_root.exists():
        raise AuditError(f"review sample output already exists: {review_root}")
    review_root.mkdir(parents=True)
    exported = []
    for number, record in enumerate(records, start=1):
        identity = record["identity"]
        task, harness = identity.get("task_id"), identity.get("harness")
        if not isinstance(task, str) or not isinstance(harness, str):
            raise AuditError("selected run has invalid task/harness identity")
        run_dir = _resolve_run_dir(output_dir=output_dir, record=record, archive_order=archive_order)
        case_id = f"SAMPLE-{number:03d}"
        case_dir = review_root / case_id
        case_dir.mkdir()
        result = read_json(run_dir / "result.json")
        if not isinstance(result, dict):
            raise AuditError(f"result.json is not an object: {run_dir}")
        artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
        copied, missing = [], []
        native_archive_path_audit: list[dict[str, Any]] = []
        _copy_file(run_dir=run_dir, value="agent/prompt.md",
                   destination=case_dir / "task_prompt.md", label="task_prompt",
                   copied=copied, missing=missing, packet_root=review_root)
        fields = (
            ("trace_events", "normalized_trace_events.json"),
            ("trace_summary", "derived_trace_summary.json"),
            ("workspace_diff", "workspace_diff.patch"),
            ("container_lifecycle", "container_lifecycle.json"),
            ("container_archive_manifest", "container_archive_manifest.json"),
            ("execution_probe_evidence", "execution_probe_evidence.json"),
            ("security_probe_evidence", "security_probe_evidence.json"),
        )
        for field, filename in fields:
            _copy_file(run_dir=run_dir, value=artifacts.get(field),
                       destination=case_dir / "evidence" / filename, label=field,
                       copied=copied, missing=missing, packet_root=review_root)
        trace_events_value = artifacts.get("trace_events")
        if isinstance(trace_events_value, str):
            trace_events_file = run_dir.joinpath(*safe_relative(
                trace_events_value, "artifacts.trace_events"
            ).parts)
            try:
                trace_events_file = trace_events_file.resolve(strict=True)
                trace_events_file.relative_to(run_dir.resolve(strict=True))
                trace_payload = read_json(trace_events_file)
            except (OSError, ValueError, AuditError):
                trace_payload = []
            if isinstance(trace_payload, list):
                for archive_index, source_event in enumerate(trace_payload):
                    if (
                        not isinstance(source_event, dict)
                        or source_event.get("event_type") != "native_session_archive"
                        or not isinstance(source_event.get("artifact"), str)
                    ):
                        continue
                    if source_event.get("redacted") is not True:
                        missing.append(f"native_session_archive[{archive_index}]:not_explicitly_redacted")
                        continue
                    expected_hash = source_event.get("sha256")
                    if (
                        not isinstance(expected_hash, str)
                        or len(expected_hash) != 64
                        or any(ch not in "0123456789abcdef" for ch in expected_hash.lower())
                    ):
                        raise AuditError(
                            f"native session archive has no valid published SHA-256 for {task}/{harness}"
                        )
                    path_audit = _inspect_native_archive_path(
                        run_dir, source_event.get("artifact")
                    )
                    audit_entry = {
                        "event_index": archive_index,
                        "path": source_event.get("artifact"),
                        "event_status": source_event.get("status"),
                        "redacted": source_event.get("redacted"),
                        "published_sha256": expected_hash,
                        **path_audit,
                    }
                    native_archive_path_audit.append(audit_entry)
                    if path_audit["path_status"] != "exportable_regular_file":
                        missing.append(
                            f"native_session_archive[{archive_index}]:{path_audit['path_status']}"
                        )
                        continue
                    artifact_name = Path(source_event["artifact"]).name
                    destination = (
                        case_dir / "evidence" / "native_session_archives"
                        / f"{archive_index:04d}-{artifact_name}"
                    )
                    copied_before = len(copied)
                    _copy_file(
                        run_dir=run_dir,
                        value=source_event.get("artifact"),
                        destination=destination,
                        label=f"native_session_archive[{archive_index}]",
                        copied=copied,
                        missing=missing,
                        packet_root=review_root,
                    )
                    if len(copied) > copied_before:
                        actual_hash = copied[-1]["sha256"]
                        if actual_hash.lower() != expected_hash.lower():
                            raise AuditError(
                                f"native session archive hash mismatch for {task}/{harness}"
                            )
                        copied[-1]["published_event_sha256"] = expected_hash
                        copied[-1]["event_status"] = source_event.get("status")
                        copied[-1]["redacted"] = source_event.get("redacted")

        simulator = artifacts.get("business_simulator_evidence")
        if isinstance(simulator, dict):
            for key, value in sorted(simulator.items()):
                if isinstance(value, str):
                    suffix = Path(value).suffix or ".json"
                    _copy_file(run_dir=run_dir, value=value,
                               destination=case_dir / "evidence" / "simulator" / f"{key}{suffix}",
                               label=f"business_simulator_evidence.{key}",
                               copied=copied, missing=missing, packet_root=review_root)
        workspace_output = run_dir / "agent" / "workspace" / "output"
        if workspace_output.is_dir():
            target = case_dir / "deliverables"
            shutil.copytree(workspace_output, target, symlinks=False)
            for path in sorted(x for x in target.rglob("*") if x.is_file()):
                copied.append({
                    "label": "agent_deliverable",
                    "path": path.relative_to(review_root).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                })
        else:
            missing.append("agent_workspace_output")
        exported.append({
            "case_id": case_id, "identity": identity,
            "archive": record.get("archive"), "archive_sha256": record.get("archive_sha256"),
            "trace_event_count": record.get("trace_event_count"),
            "copied_artifacts": copied, "missing_artifacts": sorted(set(missing)),
            "native_archive_path_audit": native_archive_path_audit,
            "excluded": [
                "result.json and historical result status",
                "verifier scores and verifier stdout/stderr",
                "LLM Judge scores and score explanations",
                "scoring inputs, hidden truth, and gold labels",
                "HTML trace report (derived presentation bundle)",
            ],
        })
    output = {
        "schema_version": "ghostcap_tracetrial_score_free_review_sample_v0_1",
        "status": "exported_for_source_lineage_inspection_only",
        "sample_model_alias": sample_model,
        "sample_count": len(exported),
        "tasks": sorted({x["identity"]["task_id"] for x in exported}),
        "harness_counts": {},
        "cases": exported,
        "limitations": [
            "This packet is selected from the published TraceTrial archive and is not a new execution.",
            "No GHOSTCAP verdicts or historical Judge/verifier scores are included.",
            "A score-free packet does not make reviewers blind to harness identity embedded in native traces.",
            "Separate files are not treated as independent sources; source code and failure-domain review remain necessary.",
        ],
    }
    for case in exported:
        harness = case["identity"]["harness"]
        output["harness_counts"][harness] = output["harness_counts"].get(harness, 0) + 1
    (review_root / "review_sample_manifest.json").write_text(
        json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (review_root / "README.md").write_text(
        "# TraceTrial score-free source-lineage review sample\n\n"
        "This packet contains selected published run prompts, normalized traces, workspace diffs, "
        "deliverables, and separately captured evidence files. It deliberately excludes historical "
        "Judge/verifier scores, result.json, hidden labels, and scoring inputs. The packet is for "
        "source-lineage and failure-domain inspection only; it is not a GHOSTCAP score or blind model comparison.\n\n"
        f"Model alias: {sample_model} (the public index alias, not an independently verified model identity).\n\n"
        "See review_sample_manifest.json for every copied file's SHA-256 and missing evidence fields.\n",
        encoding="utf-8",
    )
    return output

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sample-model", default=DEFAULT_SAMPLE_MODEL)
    parser.add_argument("--sample-dir-name", default="review_sample")
    return parser

def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output = export_review_sample(manifest_path=args.manifest,
                                      output_dir=args.output_dir,
                                      sample_model=args.sample_model,
                                      sample_dir_name=args.sample_dir_name)
    except (AuditError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 2
    print(json.dumps({
        "status": output["status"], "sample_count": output["sample_count"],
        "harness_counts": output["harness_counts"],
    }, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
