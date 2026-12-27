"""Strict ATIF v2 consolidated-trajectory reader for GHOSTCAP.

This first adapter supports trajectories documents only. Model visibility stays
unknown unless a trusted harness manifest proves exact output-byte inclusion
in the final provider request payload.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ATIF_SCHEMA = "ATIF-v2.0"
CONTEXT_SCHEMA = "ghostcap-context-evidence-0.1"
MAX_NDJSON_LINE_BYTES = 16 * 1024 * 1024
MAX_EVIDENCE_FILE_BYTES = 64 * 1024 * 1024


class AtifConversionError(ValueError):
    """Raised when ATIF or context-evidence input is unsafe or ambiguous."""


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise AtifConversionError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise AtifConversionError(f"non-standard JSON constant is not allowed: {value}")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AtifConversionError(f"cannot read {path}: {exc}") from exc
    if len(raw) > MAX_EVIDENCE_FILE_BYTES:
        raise AtifConversionError(f"{path} exceeds the {MAX_EVIDENCE_FILE_BYTES}-byte file limit")
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        if len(line) > MAX_NDJSON_LINE_BYTES:
            raise AtifConversionError(
                f"{path}:{line_number} exceeds the {MAX_NDJSON_LINE_BYTES}-byte NDJSON line limit"
            )
        try:
            value = json.loads(
                line,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
        except AtifConversionError:
            raise
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AtifConversionError(f"{path}:{line_number} is invalid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise AtifConversionError(f"{path}:{line_number} must contain a JSON object")
        records.append(value)
    if not records:
        raise AtifConversionError(f"{path} contains no NDJSON records")
    return records


def _safe_relative_file(base_dir: Path, relative: Any, label: str) -> tuple[Path, bytes]:
    if not isinstance(relative, str) or not relative:
        raise AtifConversionError(f"{label} must be a non-empty relative path")
    rel = Path(relative)
    if rel.is_absolute():
        raise AtifConversionError(f"{label} must not be an absolute path")
    root = base_dir.resolve()
    candidate = (root / rel).resolve()
    if candidate != root and root not in candidate.parents:
        raise AtifConversionError(f"{label} escapes the context-evidence directory")
    try:
        data = candidate.read_bytes()
    except OSError as exc:
        raise AtifConversionError(f"cannot read {label} {relative!r}: {exc}") from exc
    if len(data) > MAX_EVIDENCE_FILE_BYTES:
        raise AtifConversionError(f"{label} exceeds the evidence-file size limit")
    return candidate, data


def _load_context_evidence(
    manifest_path: Path | None,
    trajectory_id: str,
    tool_actions: dict[str, dict[str, Any]],
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Return action_id -> earliest proven model turn and an audit report."""
    if manifest_path is None:
        return {}, [{"status": "not_supplied", "reason": "visibility remains unknown"}]

    rows = _read_jsonl(manifest_path)
    base_dir = manifest_path.resolve().parent
    visible_at: dict[str, int] = {}
    audit: list[dict[str, Any]] = []

    for row_index, row in enumerate(rows, start=1):
        if row.get("schema_version") != CONTEXT_SCHEMA:
            raise AtifConversionError(
                f"{manifest_path}:{row_index} has unsupported context-evidence schema_version"
            )
        row_trajectory = row.get("trajectory_id")
        if not isinstance(row_trajectory, str) or not row_trajectory:
            raise AtifConversionError(f"{manifest_path}:{row_index} needs trajectory_id")
        if row_trajectory != trajectory_id:
            audit.append({
                "row": row_index, "status": "ignored",
                "reason": "different_trajectory", "trajectory_id": row_trajectory,
            })
            continue

        model_turn = row.get("model_turn")
        if not isinstance(model_turn, int) or isinstance(model_turn, bool) or model_turn < 1:
            raise AtifConversionError(f"{manifest_path}:{row_index} model_turn must be positive")
        if row.get("capture_stage") != "immediately_before_provider_dispatch":
            raise AtifConversionError(
                f"{manifest_path}:{row_index} capture_stage is not the final provider-dispatch boundary"
            )
        if not isinstance(row.get("request_id"), str) or not row["request_id"]:
            raise AtifConversionError(f"{manifest_path}:{row_index} needs request_id")

        _, request_payload = _safe_relative_file(
            base_dir, row.get("request_payload_file"), "request_payload_file"
        )
        expected_request_hash = row.get("request_payload_sha256")
        if not isinstance(expected_request_hash, str) or _sha256(request_payload) != expected_request_hash:
            raise AtifConversionError(f"{manifest_path}:{row_index} request payload SHA-256 mismatch")

        included_actions = row.get("included_actions")
        if not isinstance(included_actions, list):
            raise AtifConversionError(f"{manifest_path}:{row_index} included_actions must be a list")
        seen_in_row: set[str] = set()

        for item_index, item in enumerate(included_actions, start=1):
            if not isinstance(item, dict):
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} included_actions[{item_index}] must be an object"
                )
            action_id = item.get("action_id")
            if not isinstance(action_id, str) or not action_id:
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} included_actions[{item_index}] needs action_id"
                )
            if action_id in seen_in_row:
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} duplicates action_id {action_id!r}"
                )
            seen_in_row.add(action_id)
            action = tool_actions.get(action_id)
            if action is None:
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} references unknown tool action {action_id!r}"
                )
            action_step_id = item.get("action_step_id")
            if action_step_id != action.get("_ghostcap_step_id"):
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} action_step_id mismatch for {action_id!r}"
                )
            if model_turn <= action_step_id:
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} cannot expose {action_id!r} in its issuing model turn"
                )
            if item.get("representation") != "exact":
                audit.append({
                    "row": row_index, "action_id": action_id, "status": "unknown",
                    "reason": "non_exact_representation", "model_turn": model_turn,
                })
                continue

            _, fragment = _safe_relative_file(
                base_dir, item.get("output_fragment_file"), "output_fragment_file"
            )
            if _sha256(fragment) != item.get("output_fragment_sha256"):
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} output fragment SHA-256 mismatch for {action_id!r}"
                )
            expected_fragment = _canonical_json_bytes(action.get("output"))
            if fragment != expected_fragment:
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} output fragment is not the canonical ATIF output for {action_id!r}"
                )

            start, end = item.get("start_byte"), item.get("end_byte")
            if (
                not isinstance(start, int) or isinstance(start, bool)
                or not isinstance(end, int) or isinstance(end, bool)
                or start < 0 or end < start
            ):
                raise AtifConversionError(
                    f"{manifest_path}:{row_index} has invalid byte offsets for {action_id!r}"
                )
            if request_payload[start:end] != fragment:
                audit.append({
                    "row": row_index, "action_id": action_id, "status": "unknown",
                    "reason": "exact_output_fragment_not_present_at_attested_request_offsets",
                    "model_turn": model_turn,
                })
                continue

            current = visible_at.get(action_id)
            if current is None or model_turn < current:
                visible_at[action_id] = model_turn
            audit.append({
                "row": row_index, "action_id": action_id, "status": "verified_exact_inclusion",
                "model_turn": model_turn, "request_id": row["request_id"],
                "request_payload_sha256": expected_request_hash,
                "output_fragment_sha256": item["output_fragment_sha256"],
                "byte_range": [start, end],
            })
    return visible_at, audit


def _project_output(output: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Project ATIF output parts without guessing application-specific fields."""
    if len(output) == 1 and output[0].get("type") == "data":
        data = output[0].get("data")
        if isinstance(data, dict):
            return json.loads(json.dumps(data)), "single_data_object"
    if output and all(part.get("type") == "text" and isinstance(part.get("text"), str) for part in output):
        return {"text": "".join(part["text"] for part in output)}, "joined_text_parts"
    return {"atif_output_parts": json.loads(json.dumps(output))}, "preserved_parts_wrapper"


def convert_atif_v2_trajectory(
    atif_path: str | Path,
    *,
    trajectory_id: str,
    context_manifest: str | Path | None = None,
) -> dict[str, Any]:
    """Convert one consolidated ATIF v2 trajectory into a GHOSTCAP trace bundle."""
    if not isinstance(trajectory_id, str) or not trajectory_id:
        raise AtifConversionError("trajectory_id must be a non-empty string")
    source_path = Path(atif_path)
    records = _read_jsonl(source_path)

    header = records[0]
    if header.get("type") != "meta" or not isinstance(header.get("meta"), dict):
        raise AtifConversionError("line 1 must be an ATIF v2 meta record")
    meta = header["meta"]
    if meta.get("schema_version") != ATIF_SCHEMA:
        raise AtifConversionError(f"schema_version must be {ATIF_SCHEMA!r}")
    if meta.get("document_type") != "trajectories":
        raise AtifConversionError(
            "only document_type='trajectories' is supported; event streams must be consolidated first"
        )

    trajectory_records = [
        record for record in records
        if record.get("type") == "trajectory" and record.get("trajectory_id") == trajectory_id
    ]
    if len(trajectory_records) != 1:
        raise AtifConversionError(
            f"expected exactly one trajectory record for {trajectory_id!r}; found {len(trajectory_records)}"
        )
    trajectory = trajectory_records[0].get("trajectory")
    if not isinstance(trajectory, dict):
        raise AtifConversionError("selected trajectory body must be an object")
    if trajectory.get("parent_steps_excluded") is True:
        raise AtifConversionError("Delta Mode trajectories with excluded parent steps are not yet supported")

    step_records = [
        record for record in records
        if record.get("type") == "step" and record.get("trajectory_id") == trajectory_id
    ]
    if not step_records:
        raise AtifConversionError(f"trajectory {trajectory_id!r} has no step records")

    steps: list[dict[str, Any]] = []
    for record in step_records:
        step = record.get("step")
        if not isinstance(step, dict):
            raise AtifConversionError("step record body must be an object")
        step_id = step.get("step_id")
        if not isinstance(step_id, int) or isinstance(step_id, bool) or step_id < 1:
            raise AtifConversionError("consolidated ATIF step_id values must be positive integers")
        steps.append(step)
    steps.sort(key=lambda step: step["step_id"])
    step_ids = [step["step_id"] for step in steps]
    if step_ids != list(range(1, len(step_ids) + 1)):
        raise AtifConversionError(
            "adapter requires a self-contained trajectory with contiguous step_id values starting at 1"
        )

    tool_actions: dict[str, dict[str, Any]] = {}
    ignored_non_tool_actions = 0
    compactions: list[dict[str, Any]] = []
    ordered_actions: list[tuple[int, dict[str, Any]]] = []

    for step in steps:
        step_id = step["step_id"]
        if isinstance(step.get("compaction"), dict):
            compactions.append({"step_id": step_id, **step["compaction"]})
        actions = step.get("actions", [])
        if not isinstance(actions, list):
            raise AtifConversionError(f"step {step_id} actions must be a list")
        content = step.get("content", [])
        if not isinstance(content, list):
            raise AtifConversionError(f"step {step_id} content must be a list")
        markers = [
            part.get("action_id")
            for part in content
            if isinstance(part, dict) and part.get("type") == "action"
        ]
        if any(not isinstance(marker, str) or not marker for marker in markers):
            raise AtifConversionError(f"step {step_id} action markers must contain non-empty string IDs")
        if len(markers) != len(set(markers)):
            raise AtifConversionError(f"step {step_id} contains duplicate action markers")

        tool_by_id: dict[str, dict[str, Any]] = {}
        for action in actions:
            if not isinstance(action, dict):
                raise AtifConversionError(f"step {step_id} contains a non-object action")
            if action.get("type") != "tool":
                ignored_non_tool_actions += 1
                continue
            action_id = action.get("action_id")
            if not isinstance(action_id, str) or not action_id:
                raise AtifConversionError(f"step {step_id} tool action needs action_id")
            if action_id in tool_actions or action_id in tool_by_id:
                raise AtifConversionError(f"duplicate action_id within trajectory: {action_id!r}")
            if step.get("source") != "agent":
                raise AtifConversionError(f"tool action {action_id!r} is not inside an agent step")
            if not isinstance(action.get("name"), str) or not action["name"]:
                raise AtifConversionError(f"tool action {action_id!r} needs a name")
            if not isinstance(action.get("arguments"), dict):
                raise AtifConversionError(f"tool action {action_id!r} needs an arguments object")
            if not isinstance(action.get("output"), list):
                raise AtifConversionError(
                    f"tool action {action_id!r} has no complete output list; partial/blob-only outputs are unsupported"
                )
            if not isinstance(action.get("errored"), bool):
                raise AtifConversionError(f"tool action {action_id!r} needs explicit boolean errored status")
            for part in action["output"]:
                if not isinstance(part, dict):
                    raise AtifConversionError(f"tool action {action_id!r} has malformed output part")
                if part.get("type") == "data" and not isinstance(part.get("data"), dict):
                    raise AtifConversionError(f"tool action {action_id!r} data output must contain an object")
                if part.get("type") == "text" and not isinstance(part.get("text"), str):
                    raise AtifConversionError(f"tool action {action_id!r} text output must contain text")
            action_with_step = dict(action)
            action_with_step["_ghostcap_step_id"] = step_id
            tool_by_id[action_id] = action_with_step
            tool_actions[action_id] = action_with_step

        # Step.content action markers define generation order; missing markers
        # are rejected instead of falling back to an inferred actions[] order.
        for action_id in markers:
            action = tool_by_id.pop(action_id, None)
            if action is not None:
                ordered_actions.append((step_id, action))
        if tool_by_id:
            missing = ", ".join(sorted(tool_by_id))
            raise AtifConversionError(
                f"step {step_id} tool action(s) missing from content action markers: {missing}"
            )

    manifest_path = Path(context_manifest) if context_manifest is not None else None
    visible_at, visibility_audit = _load_context_evidence(
        manifest_path, trajectory_id, tool_actions
    )

    trace: list[dict[str, Any]] = []
    projection_report: list[dict[str, str]] = []
    source_hash = _sha256(source_path.read_bytes())

    for step_id, action in ordered_actions:
        action_id = action["action_id"]
        call_id = f"{trajectory_id}::{action_id}"
        atif_meta = {
            "trajectory_id": trajectory_id,
            "action_id": action_id,
            "step_id": step_id,
            "event_ids": action.get("event_ids", []),
            "start_time": action.get("start_time"),
            "end_time": action.get("end_time"),
            "executor": action.get("executor"),
            "environment_name": action.get("environment_name"),
            "canonical": action.get("canonical"),
        }
        call = {
            "seq": len(trace) + 1,
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": step_id,
            "tool": action["name"],
            "arguments": action["arguments"],
            "source": {"format": "ATIF-v2.0", **atif_meta},
        }
        result_value, projection = _project_output(action["output"])
        projection_report.append({"action_id": action_id, "projection": projection})
        result_event = {
            "seq": len(trace) + 2,
            "kind": "tool_result",
            "call_id": call_id,
            "ok": not action["errored"],
            "result": result_value,
            "visible_before_turn": visible_at.get(action_id),
            "source": {
                "format": "ATIF-v2.0",
                "trajectory_id": trajectory_id,
                "action_id": action_id,
                "step_id": step_id,
                "errored": action["errored"],
                "error": action.get("error"),
                "output_projection": projection,
            },
        }
        # State snapshots and effect annotations are omitted rather than guessed.
        trace.extend((call, result_event))

    warnings = [
        "state_before snapshots were not synthesized",
        "effect annotations were not synthesized; missing coverage remains unknown",
    ]
    if not visible_at:
        warnings.append("no exact model-context inclusion evidence was accepted; visibility remains unknown")
    if compactions:
        warnings.append("trajectory contains context compaction; visibility uses final-request byte evidence only")

    return {
        "schema_version": "0.6.0",
        "trace": trace,
        "conversion_report": {
            "adapter": "ghostcap-atif-v2",
            "adapter_version": "0.1.0",
            "source_file": str(source_path),
            "source_sha256": source_hash,
            "atif_schema_version": meta["schema_version"],
            "document_type": meta["document_type"],
            "trajectory_id": trajectory_id,
            "trajectory_status": trajectory.get("status"),
            "step_count": len(steps),
            "tool_action_count": len(ordered_actions),
            "ignored_non_tool_action_count": ignored_non_tool_actions,
            "compactions": compactions,
            "output_projections": projection_report,
            "visibility_evidence": visibility_audit,
            "visibility_proven_actions": sorted(visible_at),
            "state_snapshot_coverage": "not_provided",
            "effect_annotation_coverage": "not_provided",
            "warnings": warnings,
        },
    }
