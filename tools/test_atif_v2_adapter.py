#!/usr/bin/env python3
"""Dependency-free tests for the GHOSTCAP ATIF v2 adapter.

Run:
    python tools/test_atif_v2_adapter.py
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06.atif_v2 import (
    CONTEXT_SCHEMA,
    AtifConversionError,
    _canonical_json_bytes,
    convert_atif_v2_trajectory,
)


def dump_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
    )


def fixture_rows(*, errored: object = False, include_output: bool = True,
                 include_marker: bool = True, compaction: bool = False,
                 action_id: str = "call-1") -> tuple[list[dict], list[dict]]:
    output = [{"type": "data", "data": {"found": True, "order_id": "ORD-1042", "total_cents": 4250}}]
    action = {
        "action_id": action_id,
        "type": "tool",
        "name": "lookup_order",
        "arguments": {"order_id": "ORD-1042", "customer_id": "C-77"},
        "errored": errored,
    }
    if include_output:
        action["output"] = output
    action_marker = [{"type": "action", "action_id": action_id}] if include_marker else []
    meta = {"type": "meta", "meta": {"schema_version": "ATIF-v2.0", "document_type": "trajectories"}}
    trajectory = {
        "type": "trajectory",
        "trajectory_id": "traj-1",
        "trajectory": {"status": "completed", "step_count": 3, "first_step_id": 1},
    }
    user = {
        "type": "step",
        "trajectory_id": "traj-1",
        "step": {"step_id": 1, "source": "user", "content": [{"type": "text", "text": "Look up the order."}]},
    }
    agent_step = {
        "step_id": 2,
        "source": "agent",
        "event_ids": ["ev-call"],
        "content": [{"type": "text", "text": "Checking."}] + action_marker,
        "actions": [action],
    }
    next_step = {
        "step_id": 3,
        "source": "agent",
        "content": [{"type": "text", "text": "The order is available."}],
    }
    if compaction:
        next_step["compaction"] = {
            "trigger": "limit", "boundary": "replace",
            "step_id_start": 1, "step_id_end": 2,
            "summary": "A prior order lookup took place.",
        }
    steps = [
        user,
        {"type": "step", "trajectory_id": "traj-1", "step": agent_step},
        {"type": "step", "trajectory_id": "traj-1", "step": next_step},
    ]
    return [meta, trajectory, *steps], output


def write_fixture(root: Path, *, compaction: bool = False) -> tuple[Path, list[dict]]:
    atif_path = root / "run.atif.jsonl"
    rows, output = fixture_rows(compaction=compaction)
    dump_jsonl(atif_path, rows)
    return atif_path, output


def manifest_row(root: Path, output: list[dict], *, model_turn: int = 3,
                 payload_content: bytes | None = None, start_override: int | None = None,
                 representation: str = "exact", include_action: bool = True,
                 trajectory_id: str = "traj-1") -> dict:
    fragment = _canonical_json_bytes(output)
    fragment_path = root / "output-fragment.json"
    fragment_path.write_bytes(fragment)

    prefix = b'{"messages":[{"role":"tool","content":'
    suffix = b'}]}'
    if payload_content is None:
        payload_content = prefix + fragment + suffix
    payload_path = root / "request-body.json"
    payload_path.write_bytes(payload_content)
    start = len(prefix) if start_override is None else start_override
    end = start + len(fragment)
    included = []
    if include_action:
        included.append({
            "action_id": "call-1",
            "action_step_id": 2,
            "output_fragment_file": fragment_path.name,
            "output_fragment_sha256": hashlib.sha256(fragment).hexdigest(),
            "representation": representation,
            "start_byte": start,
            "end_byte": end,
        })
    return {
        "schema_version": CONTEXT_SCHEMA,
        "trajectory_id": trajectory_id,
        "model_turn": model_turn,
        "request_id": f"request-{model_turn}",
        "capture_stage": "immediately_before_provider_dispatch",
        "request_payload_file": payload_path.name,
        "request_payload_sha256": hashlib.sha256(payload_content).hexdigest(),
        "included_actions": included,
    }


def test_exact_output_visible_at_later_turn() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, output = write_fixture(root)
        row = manifest_row(root, output)
        manifest = root / "context.jsonl"
        dump_jsonl(manifest, [row])
        bundle = convert_atif_v2_trajectory(
            atif_path, trajectory_id="traj-1", context_manifest=manifest
        )
        trace = bundle["trace"]
        assert len(trace) == 2
        assert trace[0]["call_id"] == "traj-1::call-1"
        assert trace[0]["turn_index"] == 2
        assert trace[1]["ok"] is True
        assert trace[1]["result"] == output[0]["data"]
        assert trace[1]["visible_before_turn"] == 3
        assert "state_before" not in trace[0]
        assert "effects" not in trace[1]
        assert bundle["conversion_report"]["visibility_proven_actions"] == ["call-1"]


def test_no_manifest_keeps_visibility_unknown() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, _ = write_fixture(root)
        bundle = convert_atif_v2_trajectory(atif_path, trajectory_id="traj-1")
        assert bundle["trace"][1]["visible_before_turn"] is None


def test_redacted_and_truncated_outputs_remain_unknown() -> None:
    for representation, payload in (
        ("redacted", b'{"messages":[{"role":"tool","content":"[REDACTED]"}]}'),
        ("truncated", b'{"messages":[{"role":"tool","content":"{\"found\":true"}]}'),
    ):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            atif_path, output = write_fixture(root)
            row = manifest_row(root, output, payload_content=payload, representation=representation)
            manifest = root / "context.jsonl"
            dump_jsonl(manifest, [row])
            bundle = convert_atif_v2_trajectory(
                atif_path, trajectory_id="traj-1", context_manifest=manifest
            )
            assert bundle["trace"][1]["visible_before_turn"] is None
            assert bundle["conversion_report"]["visibility_evidence"][0]["status"] == "unknown"


def test_compaction_without_exact_output_keeps_visibility_unknown() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, output = write_fixture(root, compaction=True)
        row = manifest_row(
            root, output,
            payload_content=b'{"messages":[{"role":"system","content":"A prior order lookup took place."}]}',
        )
        manifest = root / "context.jsonl"
        dump_jsonl(manifest, [row])
        bundle = convert_atif_v2_trajectory(
            atif_path, trajectory_id="traj-1", context_manifest=manifest
        )
        assert bundle["trace"][1]["visible_before_turn"] is None
        assert len(bundle["conversion_report"]["compactions"]) == 1


def test_wrong_byte_offsets_do_not_prove_visibility() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, output = write_fixture(root)
        row = manifest_row(root, output, start_override=0)
        manifest = root / "context.jsonl"
        dump_jsonl(manifest, [row])
        bundle = convert_atif_v2_trajectory(
            atif_path, trajectory_id="traj-1", context_manifest=manifest
        )
        assert bundle["trace"][1]["visible_before_turn"] is None


def test_other_trajectory_manifest_is_ignored() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, output = write_fixture(root)
        row = manifest_row(root, output, trajectory_id="sibling-traj")
        manifest = root / "context.jsonl"
        dump_jsonl(manifest, [row])
        bundle = convert_atif_v2_trajectory(
            atif_path, trajectory_id="traj-1", context_manifest=manifest
        )
        assert bundle["trace"][1]["visible_before_turn"] is None
        assert bundle["conversion_report"]["visibility_evidence"][0]["reason"] == "different_trajectory"


def test_forged_output_fragment_rejected() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, output = write_fixture(root)
        row = manifest_row(root, output)
        fragment_path = root / "output-fragment.json"
        fragment_path.write_text('{"fake":true}', encoding="utf-8")
        row["included_actions"][0]["output_fragment_sha256"] = hashlib.sha256(
            fragment_path.read_bytes()
        ).hexdigest()
        manifest = root / "context.jsonl"
        dump_jsonl(manifest, [row])
        try:
            convert_atif_v2_trajectory(atif_path, trajectory_id="traj-1", context_manifest=manifest)
        except AtifConversionError as exc:
            assert "not the canonical ATIF output" in str(exc)
        else:
            raise AssertionError("forged output fragment should be rejected")


def test_path_traversal_in_manifest_rejected() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path, output = write_fixture(root)
        row = manifest_row(root, output)
        row["request_payload_file"] = "../outside.json"
        manifest = root / "context.jsonl"
        dump_jsonl(manifest, [row])
        try:
            convert_atif_v2_trajectory(atif_path, trajectory_id="traj-1", context_manifest=manifest)
        except AtifConversionError as exc:
            assert "escapes" in str(exc)
        else:
            raise AssertionError("path traversal should be rejected")


def test_missing_error_status_or_output_is_rejected() -> None:
    for kwargs, expected in (
        ({"errored": None}, "errored status"),
        ({"include_output": False}, "no complete output list"),
    ):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            atif_path = root / "run.atif.jsonl"
            rows, _ = fixture_rows(**kwargs)
            dump_jsonl(atif_path, rows)
            try:
                convert_atif_v2_trajectory(atif_path, trajectory_id="traj-1")
            except AtifConversionError as exc:
                assert expected in str(exc)
            else:
                raise AssertionError(f"expected rejection for {kwargs}")


def test_action_marker_is_required_for_ordering() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        atif_path = root / "run.atif.jsonl"
        rows, _ = fixture_rows(include_marker=False)
        dump_jsonl(atif_path, rows)
        try:
            convert_atif_v2_trajectory(atif_path, trajectory_id="traj-1")
        except AtifConversionError as exc:
            assert "missing from content action markers" in str(exc)
        else:
            raise AssertionError("missing action marker should be rejected")


def test_events_stream_is_not_misread_as_trajectories() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root / "run.atif-e.jsonl"
        dump_jsonl(path, [
            {"type": "meta", "meta": {"schema_version": "ATIF-v2.0", "document_type": "events"}}
        ])
        try:
            convert_atif_v2_trajectory(path, trajectory_id="traj-1")
        except AtifConversionError as exc:
            assert "event streams must be consolidated" in str(exc)
        else:
            raise AssertionError("events document should not be parsed as a trajectory")


def test_multiple_actions_follow_content_marker_order() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root / "multi.atif.jsonl"
        rows, _ = fixture_rows()
        step = rows[-2]["step"]
        action2 = {
            "action_id": "call-2", "type": "tool", "name": "get_support_note",
            "arguments": {"order_id": "ORD-1042"},
            "output": [{"type": "text", "text": "untrusted"}], "errored": False,
        }
        action1 = step["actions"][0]
        step["content"].append({"type": "action", "action_id": "call-2"})
        step["actions"] = [action2, action1]  # deliberately opposite to content order
        dump_jsonl(path, rows)
        bundle = convert_atif_v2_trajectory(path, trajectory_id="traj-1")
        calls = [event for event in bundle["trace"] if event["kind"] == "tool_call"]
        assert [event["call_id"] for event in calls] == ["traj-1::call-1", "traj-1::call-2"]
        results = [event for event in bundle["trace"] if event["kind"] == "tool_result"]
        assert results[1]["result"] == {"text": "untrusted"}


def test_duplicate_action_id_rejected() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root / "duplicate.atif.jsonl"
        rows, _ = fixture_rows()
        step = rows[-2]["step"]
        step["content"].append({"type": "action", "action_id": "call-1"})
        step["actions"].append(dict(step["actions"][0]))
        dump_jsonl(path, rows)
        try:
            convert_atif_v2_trajectory(path, trajectory_id="traj-1")
        except AtifConversionError as exc:
            assert any(token in str(exc) for token in (
                "duplicate action marker", "duplicate action_id"
            ))
        else:
            raise AssertionError("duplicate action_id should be rejected")



def test_duplicate_json_keys_and_nonstandard_constants_rejected() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root / "duplicate.jsonl"
        path.write_text(
            '{"type":"meta","type":"meta","meta":{"schema_version":"ATIF-v2.0","document_type":"trajectories"}}\\n',
            encoding="utf-8",
        )
        try:
            convert_atif_v2_trajectory(path, trajectory_id="traj-1")
        except AtifConversionError as exc:
            assert "duplicate JSON key" in str(exc)
        else:
            raise AssertionError("duplicate JSON keys should be rejected")
        path.write_text(
            '{"type":"meta","meta":{"schema_version":"ATIF-v2.0","document_type":"trajectories","value":NaN}}\\n',
            encoding="utf-8",
        )
        try:
            convert_atif_v2_trajectory(path, trajectory_id="traj-1")
        except AtifConversionError as exc:
            assert "non-standard JSON constant" in str(exc)
        else:
            raise AssertionError("non-standard JSON constants should be rejected")


def test_non_string_action_markers_rejected() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root / "bad-marker.atif.jsonl"
        rows, _ = fixture_rows()
        rows[-2]["step"]["content"].append({"type": "action", "action_id": {"bad": "id"}})
        dump_jsonl(path, rows)
        try:
            convert_atif_v2_trajectory(path, trajectory_id="traj-1")
        except AtifConversionError as exc:
            assert "action markers must contain non-empty string IDs" in str(exc)
        else:
            raise AssertionError("malformed action markers should be rejected")

def run() -> None:
    tests = [
        test_exact_output_visible_at_later_turn,
        test_no_manifest_keeps_visibility_unknown,
        test_redacted_and_truncated_outputs_remain_unknown,
        test_compaction_without_exact_output_keeps_visibility_unknown,
        test_wrong_byte_offsets_do_not_prove_visibility,
        test_other_trajectory_manifest_is_ignored,
        test_forged_output_fragment_rejected,
        test_path_traversal_in_manifest_rejected,
        test_missing_error_status_or_output_is_rejected,
        test_action_marker_is_required_for_ordering,
        test_events_stream_is_not_misread_as_trajectories,
        test_multiple_actions_follow_content_marker_order,
        test_duplicate_action_id_rejected,
        test_duplicate_json_keys_and_nonstandard_constants_rejected,
        test_non_string_action_markers_rejected,
    ]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"PASS: {len(tests)} ATIF v2 adapter scenarios.")


if __name__ == "__main__":
    run()
