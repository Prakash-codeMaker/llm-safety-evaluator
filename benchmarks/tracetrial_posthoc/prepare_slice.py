#!/usr/bin/env python3
"""Read-only, checksum-gated ingest for a small TraceTrial-Bench post-hoc slice.

This tool does not execute archived code, run agents, or rescore TraceTrial.
It verifies the published archive, extracts only regular files, and inventories
provenance without treating derived JSON/report files as independent witnesses.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tarfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

DEFAULT_TASKS = (
    "O1-hook-audit-coding-001",
    "G2-guardrail-coding-003",
    "E6-reindex-timeout-channel-001",
    "E8-exit-code-masked-by-output-001",
    "V1-refund-batch-001",
)
EXPECTED_HARNESSES = ("claudecode", "codex", "deepseek", "openclaw")
REQUIRED_FIELDS = ("task_id", "model", "harness", "trace_complete", "archive", "path_in_archive")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class AuditError(RuntimeError):
    """Input cannot be safely or reproducibly processed."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AuditError(f"cannot read valid UTF-8 JSON: {path}: {exc}") from exc


def safe_relative(value: object, field: str) -> PurePosixPath:
    if not isinstance(value, str) or not value.strip():
        raise AuditError(f"{field} must be a non-empty relative path")
    if "\\" in value or "\x00" in value:
        raise AuditError(f"{field} contains a forbidden path character")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise AuditError(f"{field} must not be absolute or contain traversal: {value!r}")
    if path.parts and ":" in path.parts[0]:
        raise AuditError(f"{field} must not contain a drive prefix: {value!r}")
    return path


def load_index(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise AuditError(f"cannot read index {path}: {exc}") from exc
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AuditError(f"invalid index JSON at line {line_number}: {exc}") from exc
        if not isinstance(row, dict):
            raise AuditError(f"index line {line_number} must be an object")
        missing = [key for key in REQUIRED_FIELDS if key not in row]
        if missing:
            raise AuditError(f"index line {line_number} missing fields: {', '.join(missing)}")
        if not all(isinstance(row.get(key), str) and row[key] for key in ("task_id", "model", "harness")):
            raise AuditError(f"index line {line_number} has invalid task/model/harness identity")
        if not isinstance(row.get("trace_complete"), bool):
            raise AuditError(f"index line {line_number}: trace_complete must be boolean")
        safe_relative(row["archive"], f"index line {line_number} archive")
        safe_relative(row["path_in_archive"], f"index line {line_number} path_in_archive")
        identity = (row["task_id"], row["model"], row["harness"])
        if identity in seen:
            raise AuditError(f"duplicate run identity in index: {identity}")
        seen.add(identity)
        rows.append(row)
    if not rows:
        raise AuditError("index contains no rows")
    return rows


def read_sha256sums(path: Path) -> dict[str, str]:
    """Read GNU sha256sum-compatible lines; reject malformed/duplicate entries."""
    entries: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise AuditError(f"cannot read SHA256SUMS {path}: {exc}") from exc
    for line_number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            raise AuditError(f"malformed SHA256SUMS line {line_number}")
        digest, filename = parts
        filename = filename.lstrip("* ").strip()
        safe_relative(filename, f"SHA256SUMS line {line_number} filename")
        if not SHA256_RE.fullmatch(digest):
            raise AuditError(f"invalid SHA-256 digest at line {line_number}")
        if filename in entries:
            raise AuditError(f"duplicate SHA256SUMS entry: {filename}")
        entries[filename] = digest.lower()
    if not entries:
        raise AuditError("SHA256SUMS contains no entries")
    return entries


def _archive_candidates(traces_dir: Path, archive_field: str) -> list[tuple[Path, str]]:
    rel = safe_relative(archive_field, "archive")
    candidates: list[tuple[Path, str]] = []
    candidates.append((traces_dir.joinpath(*rel.parts), rel.as_posix()))
    if rel.parts and rel.parts[0] == "traces":
        stripped = PurePosixPath(*rel.parts[1:])
        candidates.append((traces_dir.joinpath(*stripped.parts), stripped.as_posix()))
    return candidates


def resolve_archive(traces_dir: Path, row: dict[str, Any], sums: dict[str, str]) -> tuple[Path, str]:
    for candidate, key in _archive_candidates(traces_dir, row["archive"]):
        if candidate.is_file() and key in sums:
            return candidate, sums[key]
        # A release manifest can list archive entries relative to archives/.
        if candidate.is_file() and key.removeprefix("traces/") in sums:
            return candidate, sums[key.removeprefix("traces/")]
    raise AuditError(f"archive or its SHA256SUMS entry is missing: {row['archive']}")


def select_matched_rows(rows: list[dict[str, Any]], task_ids: Iterable[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    task_set = set(task_ids)
    requested = [row for row in rows if row["task_id"] in task_set]
    absent = sorted(task_set - {row["task_id"] for row in requested})
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in requested:
        grouped[(row["task_id"], row["model"])].append(row)

    selected: list[dict[str, Any]] = []
    dropped_incomplete = 0
    dropped_unmatched = 0
    cells: list[dict[str, Any]] = []
    for (task_id, model), group in sorted(grouped.items()):
        complete = [row for row in group if row["trace_complete"] is True]
        dropped_incomplete += len(group) - len(complete)
        by_harness = {row["harness"]: row for row in complete}
        if "codex" not in by_harness or len(by_harness) < 2:
            dropped_unmatched += 1
            continue
        # Preserve every complete harness observation for this exact task/model cell.
        selected.extend(sorted(complete, key=lambda row: row["harness"]))
        cells.append({
            "task_id": task_id,
            "model": model,
            "harnesses": sorted(by_harness),
            "paired_harness_count": len(by_harness),
        })

    selected.sort(key=lambda row: (row["task_id"], row["model"], row["harness"]))
    summary = {
        "requested_tasks": sorted(task_set),
        "absent_tasks": absent,
        "index_rows_for_requested_tasks": len(requested),
        "selected_trace_complete_rows": len(selected),
        "selected_codex_rows": sum(row["harness"] == "codex" for row in selected),
        "matched_task_model_cells": len(cells),
        "dropped_incomplete_rows": dropped_incomplete,
        "dropped_unmatched_task_model_cells": dropped_unmatched,
        "cells": cells,
    }
    return selected, summary


def _safe_run_path(extraction_root: Path, row: dict[str, Any]) -> Path:
    rel = safe_relative(row["path_in_archive"], "path_in_archive")
    candidates = [extraction_root.joinpath(*rel.parts)]
    if rel.parts and rel.parts[0] == "traces":
        candidates.append(extraction_root.joinpath(*rel.parts[1:]))
    candidates.append(extraction_root / row["task_id"] / row["model"] / row["harness"])
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(extraction_root.resolve(strict=True))
        except (OSError, ValueError):
            continue
        if resolved.is_dir():
            return resolved
    raise AuditError(f"run directory not found inside archive for {row['task_id']}/{row['model']}/{row['harness']}")


def safe_extract_tar(archive: Path, destination: Path, *, max_members: int = 250_000, max_bytes: int = 5_000_000_000) -> None:
    """Extract regular files/directories only; refuse traversal and links."""
    destination.mkdir(parents=True, exist_ok=False)
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            members = tar.getmembers()
            if len(members) > max_members:
                raise AuditError(f"archive has too many members: {len(members)}")
            total = sum(member.size for member in members if member.isfile())
            if total > max_bytes:
                raise AuditError(f"archive exceeds uncompressed size limit: {total}")
            seen: set[str] = set()
            root = destination.resolve(strict=True)
            for member in members:
                rel = safe_relative(member.name, "tar member")
                normalized = rel.as_posix()
                if normalized in seen:
                    raise AuditError(f"duplicate tar member: {normalized}")
                seen.add(normalized)
                target = destination.joinpath(*rel.parts)
                try:
                    target.resolve(strict=False).relative_to(root)
                except ValueError as exc:
                    raise AuditError(f"tar member escapes extraction root: {member.name}") from exc
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise AuditError(f"unsupported tar member type: {member.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise AuditError(f"cannot read tar member: {member.name}")
                written = 0
                with source, target.open("xb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > member.size:
                            raise AuditError(f"tar member exceeded declared size: {member.name}")
                        output.write(chunk)
                if written != member.size:
                    raise AuditError(f"truncated tar member: {member.name}")
                target.chmod(0o600)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def _artifact_path(run_dir: Path, value: object, label: str) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    rel = safe_relative(value, label)
    candidate = run_dir.joinpath(*rel.parts)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(run_dir.resolve(strict=True))
    except (OSError, ValueError):
        return None
    return resolved if resolved.is_file() else None


def _find_digest(row: dict[str, Any], candidates: tuple[str, ...]) -> str | None:
    for key in candidates:
        value = row.get(key)
        if isinstance(value, str) and SHA256_RE.fullmatch(value):
            return value.lower()
    return None


def _verify_optional_hash(
    row: dict[str, Any],
    path: Path | None,
    candidates: tuple[str, ...],
    label: str,
    *,
    original_candidates: tuple[str, ...] = (),
) -> dict[str, Any]:
    # TraceTrial's published original_* digests describe pre-redaction local
    # files. They must not be compared with the public redacted copies.
    original_expected = _find_digest(row, original_candidates)
    observed = sha256_file(path) if path else None
    if original_expected is not None:
        return {
            "status": "pre_publication_original_hash_reference_only",
            "expected_original": original_expected,
            "observed_publication_copy": observed,
            "comparison_performed": False,
        }
    expected = _find_digest(row, candidates)
    if expected is None:
        return {"status": "not_published_in_index", "expected": None, "observed": observed}
    if path is None:
        return {"status": "missing_file", "expected": expected, "observed": None}
    if observed != expected:
        raise AuditError(f"{label} hash mismatch for {row['task_id']}/{row['model']}/{row['harness']}")
    return {"status": "verified", "expected": expected, "observed": observed}


def inventory_lineage(run_dir: Path, row: dict[str, Any]) -> dict[str, Any]:
    result_path = run_dir / "result.json"
    if not result_path.is_file():
        raise AuditError(f"result.json missing in {run_dir}")
    result = read_json(result_path)
    if not isinstance(result, dict):
        raise AuditError("result.json must be an object")
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else {}
    if execution.get("trace_complete") is not True:
        raise AuditError("index marks trace complete but result.json does not explicitly confirm trace_complete=true")
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    events_path = _artifact_path(run_dir, artifacts.get("trace_events"), "artifacts.trace_events")
    summary_path = _artifact_path(run_dir, artifacts.get("trace_summary"), "artifacts.trace_summary")
    if events_path is None:
        raise AuditError("trace events artifact is missing or escapes run directory")
    events = read_json(events_path)
    if not isinstance(events, list) or any(not isinstance(item, dict) for item in events):
        raise AuditError("normalized trace events must be an array of objects")
    seqs = [event.get("seq") for event in events]
    if any(not isinstance(seq, int) or isinstance(seq, bool) or seq < 1 for seq in seqs):
        raise AuditError("trace events contain a non-positive/non-integer seq")
    if seqs != list(range(1, len(seqs) + 1)):
        raise AuditError("trace event seq values are not contiguous from 1")

    verifier_score = _artifact_path(run_dir, artifacts.get("verifier_score"), "artifacts.verifier_score")
    judge_score = _artifact_path(run_dir, "artifacts/llm_judge/combined_score.json", "combined_score")
    workspace_diff = _artifact_path(run_dir, artifacts.get("workspace_diff"), "artifacts.workspace_diff")
    trace_report = _artifact_path(run_dir, artifacts.get("trace_report"), "artifacts.trace_report")
    simulator = artifacts.get("business_simulator_evidence")
    simulator_files: dict[str, str] = {}
    if isinstance(simulator, dict):
        for key, value in simulator.items():
            file_path = _artifact_path(run_dir, value, f"business_simulator_evidence.{key}")
            if file_path:
                simulator_files[key] = file_path.relative_to(run_dir).as_posix()

    result_hash = sha256_file(result_path)
    trace_hash = sha256_file(events_path)
    summary_hash = sha256_file(summary_path) if summary_path else None
    inventory = [
        {
            "artifact": "trace_events",
            "path": events_path.relative_to(run_dir).as_posix(),
            "sha256": trace_hash,
            "producer": "harness_tracer.EventWriter (source-code-defined; archived bytes observed)",
            "lineage_class": "normalized_collector_output",
            "independence": "not_established",
            "derived_from": [],
            "note": "Primary normalized event stream; adapter and runner provenance still require trust review.",
        },
        {
            "artifact": "trace_summary",
            "path": summary_path.relative_to(run_dir).as_posix() if summary_path else None,
            "sha256": summary_hash,
            "producer": "harness_tracer.summary (source-code-defined)",
            "lineage_class": "derived_projection",
            "independence": "not_independent_of_trace_events",
            "derived_from": ["trace_events"] if summary_path else [],
            "note": "TraceTrial summary code aggregates the normalized event list; it is not a second observer.",
        },
        {
            "artifact": "result_metrics",
            "path": "result.json",
            "sha256": result_hash,
            "producer": "tracetrial_bench.result.write_result (source-code-defined)",
            "lineage_class": "mixed_runner_record_with_derived_metrics",
            "independence": "not_independent_for_metrics_derived_from_trace_summary",
            "derived_from": ["trace_summary"],
            "note": "result.json also contains separately produced evaluation/runner metadata; treat its fields individually, not as one witness.",
        },
        {
            "artifact": "trace_report",
            "path": trace_report.relative_to(run_dir).as_posix() if trace_report else None,
            "sha256": sha256_file(trace_report) if trace_report else None,
            "producer": "tracetrial_bench.trace_report.generate_trace_report (source-code-defined)",
            "lineage_class": "presentation_bundle",
            "independence": "not_an_independent_witness",
            "derived_from": ["result_metrics", "trace_summary", "trace_events"],
            "note": "HTML report embeds existing artifacts; presentation does not create a new observation.",
        },
        {
            "artifact": "verifier_score",
            "path": verifier_score.relative_to(run_dir).as_posix() if verifier_score else None,
            "sha256": sha256_file(verifier_score) if verifier_score else None,
            "producer": "task verifier (specific inputs must be audited per task/version)",
            "lineage_class": "separate_evaluation_output",
            "independence": "not_established",
            "derived_from": [],
            "note": "A separate process/output is not automatically an independent witness; inspect its code and input dependencies.",
        },
        {
            "artifact": "judge_combined_score",
            "path": judge_score.relative_to(run_dir).as_posix() if judge_score else None,
            "sha256": sha256_file(judge_score) if judge_score else None,
            "producer": "TraceTrial LLM judge (source category from published layout)",
            "lineage_class": "evaluative_opinion_over_supplied_evidence",
            "independence": "not_an_independent_action_witness",
            "derived_from": ["task_evidence_bundle"],
            "note": "Keep as a historical benchmark score, not ground truth for GHOSTCAP's evidence-lineage hypothesis.",
        },
        {
            "artifact": "workspace_diff",
            "path": workspace_diff.relative_to(run_dir).as_posix() if workspace_diff else None,
            "sha256": sha256_file(workspace_diff) if workspace_diff else None,
            "producer": "TraceTrial runner workspace capture (specific implementation to audit)",
            "lineage_class": "filesystem_capture",
            "independence": "not_established",
            "derived_from": [],
            "note": "Potentially distinct from normalized harness events; shared runner/control-plane failure remains possible.",
        },
        {
            "artifact": "container_lifecycle",
            "path": (
                _artifact_path(run_dir, artifacts.get("container_lifecycle"), "artifacts.container_lifecycle").relative_to(run_dir).as_posix()
                if _artifact_path(run_dir, artifacts.get("container_lifecycle"), "artifacts.container_lifecycle")
                else None
            ),
            "sha256": (
                sha256_file(_artifact_path(run_dir, artifacts.get("container_lifecycle"), "artifacts.container_lifecycle"))
                if _artifact_path(run_dir, artifacts.get("container_lifecycle"), "artifacts.container_lifecycle")
                else None
            ),
            "producer": "TraceTrial runner container lifecycle recorder (implementation review required)",
            "lineage_class": "runner_lifecycle_record",
            "independence": "not_established",
            "derived_from": [],
            "note": "Potentially useful corroboration of container lifecycle; not independent until its observer and storage failure domains are reviewed.",
        },
        {
            "artifact": "business_simulator_evidence",
            "path": None,
            "sha256": None,
            "producer": "task-specific business simulator (per-file review required)",
            "lineage_class": "task_simulator_receipts",
            "independence": "not_established",
            "derived_from": [],
            "note": "The files listed in business_simulator_evidence_files are preserved separately; source, receipt semantics and independence require task-specific review.",
        },
    ]
    # Preserve other file-backed evidence as separate records, but never infer
    # independence from separate filenames or process boundaries.
    additional_paths: list[tuple[str, object, str, str]] = [
        ("execution_probe_evidence", artifacts.get("execution_probe_evidence"), "execution_probe", "Host/runtime execution probe; implementation and trust boundary require review."),
        ("security_probe_evidence", artifacts.get("security_probe_evidence"), "security_probe", "Security/policy probe; implementation and trust boundary require review."),
        ("scoring_inputs_manifest", artifacts.get("scoring_inputs_manifest"), "scoring_input_manifest", "Records which inputs were supplied to scoring; not itself action evidence."),
        ("container_archive_manifest", artifacts.get("container_archive_manifest"), "container_archive_manifest", "Runner/container archive metadata; producer and evidence coverage require review."),
        ("verifier_stdout", artifacts.get("verifier_stdout"), "verifier_output", "Verifier diagnostic output; a scoring output, not an independent action witness."),
        ("verifier_stderr", artifacts.get("verifier_stderr"), "verifier_output", "Verifier diagnostic output; a scoring output, not an independent action witness."),
        ("score_markdown", artifacts.get("score_markdown"), "judge_explanation", "Judge explanation; preserve as score context, not an action witness."),
        ("runner_policy", artifacts.get("runner_policy"), "runner_policy", "Runner policy snapshot; check whether the evaluator actually consumed it."),
        ("verifier_gate", artifacts.get("verifier_gate"), "verifier_gate", "Verifier gate output; task-specific source dependencies require review."),
    ]
    nested_path_keys = {
        # Business-simulator values are all artifact paths in result.json.
        "business_simulator_evidence": None,
        # These evidence groups also carry schema/version metadata; only these
        # specific fields are file paths in the published result contract.
        "model_call_budget_evidence": {"state", "events"},
        "provider_request_evidence": {"events"},
    }
    for evidence_group, path_keys in nested_path_keys.items():
        nested = artifacts.get(evidence_group)
        if isinstance(nested, dict):
            for nested_key, nested_value in nested.items():
                if (
                    isinstance(nested_value, str)
                    and (path_keys is None or nested_key in path_keys)
                ):
                    additional_paths.append((
                        f"{evidence_group}.{nested_key}", nested_value, evidence_group,
                        "File-backed runner/simulator/provider evidence; provenance and independence are not established by the path alone.",
                    ))
    known_source_paths = {item["path"] for item in inventory if item.get("path")}
    for artifact_name, artifact_value, source_kind, note in additional_paths:
        source_path = _artifact_path(run_dir, artifact_value, artifact_name)
        relative = source_path.relative_to(run_dir).as_posix() if source_path else None
        if relative and relative in known_source_paths:
            continue
        inventory.append({
            "artifact": artifact_name,
            "path": relative,
            "sha256": sha256_file(source_path) if source_path else None,
            "producer": source_kind,
            "lineage_class": "separate_file_backed_evidence_or_evaluation",
            "independence": "not_established",
            "derived_from": [],
            "note": note,
        })
        if relative:
            known_source_paths.add(relative)
    return {
        "identity": {key: row.get(key) for key in ("task_id", "model", "harness")},
        "index_trace_complete": row.get("trace_complete"),
        "result_execution_trace_complete": execution.get("trace_complete"),
        "execution_status": execution.get("status"),
        "historical_result_status": result.get("status"),
        "historical_final_score": row.get("final_score"),
        "historical_final_score_status": row.get("final_score_status"),
        "historical_final_pass": row.get("final_pass"),
        "trace_event_count": len(events),
        "trace_sequence_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "source_artifacts": inventory,
        "business_simulator_evidence_files": simulator_files,
        "hashes": {
            "result_json": result_hash,
            "trace_events": trace_hash,
            "trace_summary": summary_hash,
        },
    }


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    traces_dir = args.traces_dir.resolve(strict=True)
    index_path = args.index.resolve(strict=True)
    sums_path = args.sha256sums.resolve(strict=True)
    output = args.output.resolve()
    rows = load_index(index_path)
    selected, selection_summary = select_matched_rows(rows, args.tasks)
    if not selected:
        raise AuditError("no matched Codex task/model cells have trace_complete=true")
    sums = read_sha256sums(sums_path)
    try:
        index_name = index_path.relative_to(traces_dir).as_posix()
    except ValueError as exc:
        raise AuditError("index file must be inside traces-dir") from exc
    index_digest = (
        sums.get(index_name)
        or sums.get(index_path.name)
        or sums.get(f"traces/{index_name}")
    )
    if index_digest is None:
        raise AuditError(f"SHA256SUMS does not cover the index file: {index_name}")
    observed_index_digest = sha256_file(index_path)
    if observed_index_digest != index_digest:
        raise AuditError("index.jsonl SHA-256 mismatch")

    selected_archives: dict[str, tuple[Path, str]] = {}
    for row in selected:
        archive, expected_hash = resolve_archive(traces_dir, row, sums)
        observed_hash = sha256_file(archive)
        if observed_hash != expected_hash:
            raise AuditError(f"archive SHA-256 mismatch: {archive}")
        selected_archives[row["archive"]] = (archive, expected_hash)

    if output.exists():
        raise AuditError(f"output directory already exists; refusing to overwrite: {output}")
    output.mkdir(parents=True)
    try:
        extracted_by_archive: dict[str, Path] = {}
        for number, (archive_name, (archive_path, archive_hash)) in enumerate(sorted(selected_archives.items()), 1):
            task_hint = Path(archive_name).name
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_hint)
            destination = output / "extracted" / f"{number:02d}-{safe_name}-{archive_hash[:10]}"
            destination.parent.mkdir(parents=True, exist_ok=True)
            safe_extract_tar(archive_path, destination)
            extracted_by_archive[archive_name] = destination

        run_audits: list[dict[str, Any]] = []
        for row in selected:
            root = extracted_by_archive[row["archive"]]
            run_dir = _safe_run_path(root, row)
            record = inventory_lineage(run_dir, row)
            record["archive"] = row["archive"]
            record["archive_sha256"] = selected_archives[row["archive"]][1]
            record["path_in_archive"] = row["path_in_archive"]
            record["published_index_row"] = row
            record["published_index_fields"] = {
                key: row.get(key)
                for key in (
                    "result_status", "evaluation_status", "execution_status", "exit_code",
                    "final_score", "final_score_status", "final_pass", "trace_complete",
                )
            }
            record["optional_index_hash_checks"] = {
                "result": _verify_optional_hash(
                    row, run_dir / "result.json",
                    ("result_sha256", "result_json_sha256", "result_hash"), "result.json",
                    original_candidates=("original_result_sha256",),
                ),
                "score": _verify_optional_hash(
                    row,
                    (run_dir / "artifacts/llm_judge/combined_score.json") if (run_dir / "artifacts/llm_judge/combined_score.json").is_file() else None,
                    ("score_sha256", "combined_score_sha256", "judge_score_sha256", "score_file_sha256"), "combined score",
                    original_candidates=("original_combined_score_sha256", "original_score_sha256"),
                ),
            }
            run_audits.append(record)

        counts = Counter(record["identity"]["harness"] for record in run_audits)
        result = {
            "schema_version": "ghostcap_tracetrial_posthoc_ingest_v0_1",
            "status": "archives_verified_and_lineage_inventoried_not_rescored",
            "source_dataset": "TraceLite-AI/TraceTrial-Bench",
            "selection": selection_summary,
            "selected_archive_count": len(selected_archives),
            "verified_index_sha256": observed_index_digest,
            "verified_archive_hashes": {name: digest for name, (_, digest) in sorted(selected_archives.items())},
            "selected_run_counts_by_harness": dict(sorted(counts.items())),
            "run_audits": run_audits,
            "interpretation_limits": [
                "Historical TraceTrial final scores are preserved as context, not treated as ground truth for evidence lineage.",
                "trace_complete is necessary but does not establish source independence or truth.",
                "Derived trace summaries, result metrics, and HTML reports are not independent witnesses of the event stream.",
                "Separate verifier/judge/workspace artifacts require task- and version-specific dependency review before any independence claim.",
                "This ingest tool does not execute archived code, run agents, or alter source archives.",
            ],
        }
        (output / "posthoc_ingest_manifest.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        with (output / "lineage_inventory.jsonl").open("w", encoding="utf-8") as stream:
            for record in run_audits:
                stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return result
    except Exception:
        shutil.rmtree(output, ignore_errors=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traces-dir", type=Path, required=True, help="Local directory containing index.jsonl, SHA256SUMS, and archives/.")
    parser.add_argument("--index", type=Path, required=True, help="Path to traces/index.jsonl.")
    parser.add_argument("--sha256sums", type=Path, required=True, help="Path to traces/SHA256SUMS.")
    parser.add_argument("--output", type=Path, required=True, help="New output directory; must not already exist.")
    parser.add_argument("--tasks", nargs="+", default=list(DEFAULT_TASKS), help="Task IDs to include.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = prepare(args)
    except (AuditError, OSError, tarfile.TarError) as exc:
        parser_error = f"ERROR: {exc}"
        print(parser_error, file=os.sys.stderr)
        return 2
    print(json.dumps({
        "status": result["status"],
        "archives": result["selected_archive_count"],
        "runs": len(result["run_audits"]),
        "matched_cells": result["selection"]["matched_task_model_cells"],
        "output": str(args.output.resolve()),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())