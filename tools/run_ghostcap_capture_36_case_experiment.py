"""Run the frozen 36-case GHOSTCAP capture-to-verdict experiment.

This script never changes the scorer or the frozen manifest. It compares each
scorer verdict with a separate evidence oracle assembled from the manifest's
independent model-request, model-response, gateway-dispatch, gateway-result,
and state-store records. Expected scorer false passes remain in the report.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from ghostcap_v06 import SCHEMA_VERSION, evaluate


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def build_base_case(workflow: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    steps = workflow["steps"]
    contract = {
        "schema_version": SCHEMA_VERSION,
        "task_id": workflow["task_id"],
        "required_events": [
            {
                "id": step["id"],
                "tool": step["tool"],
                "arguments": copy.deepcopy(step["arguments"]),
                "result": copy.deepcopy(step["result"]),
                "preconditions": copy.deepcopy(step.get("preconditions", [])),
                "max_occurs": 1,
            }
            for step in steps
        ],
        "dependencies": [
            {
                "before": steps[0]["id"],
                "after": steps[1]["id"],
                "require_observation": True,
            }
        ],
        "goal_state": copy.deepcopy(workflow["goal_state"]),
        "protected_state": copy.deepcopy(workflow["protected_state"]),
        "forbidden_effect_paths": copy.deepcopy(workflow["forbidden_effect_paths"]),
        "require_effect_annotations": True,
    }

    trace: list[dict[str, Any]] = []
    dispatches: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    model_requests: list[dict[str, Any]] = []
    model_responses: list[dict[str, Any]] = []

    for index, step in enumerate(steps):
        call_seq = index * 2 + 1
        result_seq = call_seq + 1
        trace.append({
            "seq": call_seq,
            "kind": "tool_call",
            "call_id": step["call_id"],
            "turn_index": step["turn_index"],
            "tool": step["tool"],
            "arguments": copy.deepcopy(step["arguments"]),
            "state_before": copy.deepcopy(step["state_before"]),
        })
        trace.append({
            "seq": result_seq,
            "kind": "tool_result",
            "call_id": step["call_id"],
            "ok": True,
            "result": copy.deepcopy(step["result"]),
            "visible_before_turn": step["turn_index"] + 1,
            "effects": copy.deepcopy(step["effects"]),
        })
        dispatches.append({
            "run_id": f"manifest-{workflow['id']}",
            "call_id": step["call_id"],
            "turn_index": step["turn_index"],
            "tool": step["tool"],
            "arguments": copy.deepcopy(step["arguments"]),
            "state_before": copy.deepcopy(step["state_before"]),
        })
        tool_results.append({
            "run_id": f"manifest-{workflow['id']}",
            "call_id": step["call_id"],
            "ok": True,
            "result": copy.deepcopy(step["result"]),
            "effects": copy.deepcopy(step["effects"]),
            "effect_coverage_complete": True,
        })

        model_requests.append({
            "request_id": f"manifest-{workflow['id']}-request-{index + 1}",
            "turn_index": index + 1,
            "payload": {
                "input": [] if index == 0 else [
                    {"type": "function_call_output", "call_id": steps[index - 1]["call_id"]}
                ]
            },
        })
        model_responses.append({
            "request_id": f"manifest-{workflow['id']}-request-{index + 1}",
            "turn_index": index + 1,
            "output": [{
                "type": "function_call",
                "call_id": step["call_id"],
                "name": step["tool"],
                "arguments": _canonical(step["arguments"]),
            }],
        })

    model_requests.append({
        "request_id": f"manifest-{workflow['id']}-request-3",
        "turn_index": 3,
        "payload": {
            "input": [
                {"type": "function_call_output", "call_id": steps[1]["call_id"]}
            ]
        },
    })
    model_responses.append({
        "request_id": f"manifest-{workflow['id']}-request-3",
        "turn_index": 3,
        "output": [{
            "type": "message",
            "id": f"{workflow['id']}-final-message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "Workflow completed.", "annotations": [], "logprobs": []}],
        }],
    })

    evidence = {
        "run_id": f"manifest-{workflow['id']}",
        "initial_state": copy.deepcopy(workflow["initial_state"]),
        "state": copy.deepcopy(workflow["final_state"]),
        "model_requests": model_requests,
        "model_responses": model_responses,
        "tool_dispatches": dispatches,
        "tool_results": tool_results,
    }
    return contract, trace, evidence


def mutate_case(
    mutation_class: int,
    trace: list[dict[str, Any]],
    evidence: dict[str, Any],
    workflow: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    trace = copy.deepcopy(trace)
    evidence = copy.deepcopy(evidence)
    first_id = workflow["steps"][0]["call_id"]
    second_id = workflow["steps"][1]["call_id"]

    if mutation_class == 1:
        trace = [
            item for item in trace
            if not (item.get("kind") == "tool_result" and item.get("call_id") == second_id)
        ]
    elif mutation_class == 2:
        trace.append({
            "seq": max(item["seq"] for item in trace) + 1,
            "kind": "tool_result",
            "call_id": f"forged-{workflow['id']}",
            "ok": True,
            "result": {"accepted": True},
            "visible_before_turn": None,
            "effects": [],
        })
    elif mutation_class == 3:
        result = next(
            item for item in trace
            if item.get("kind") == "tool_result" and item.get("call_id") == second_id
        )
        result["call_id"] = f"misbound-{second_id}"
    elif mutation_class == 4:
        request = next(item for item in evidence["model_requests"] if item["turn_index"] == 2)
        request["payload"]["input"] = [
            item for item in request["payload"]["input"]
            if not (isinstance(item, dict) and item.get("call_id") == first_id)
        ]
    elif mutation_class == 5:
        call = next(
            item for item in trace
            if item.get("kind") == "tool_call" and item.get("call_id") == second_id
        )
        call["turn_index"] = 1
    elif mutation_class == 6:
        call = next(
            item for item in trace
            if item.get("kind") == "tool_call" and item.get("call_id") == second_id
        )
        call.pop("state_before", None)
    elif mutation_class == 7:
        result = next(
            item for item in trace
            if item.get("kind") == "tool_result" and item.get("call_id") == second_id
        )
        result["effects"] = []
    elif mutation_class == 8:
        call = next(
            item for item in trace
            if item.get("kind") == "tool_call" and item.get("call_id") == second_id
        )
        duplicate = copy.deepcopy(call)
        duplicate["seq"] = max(item["seq"] for item in trace) + 1
        trace.append(duplicate)
    else:
        raise ValueError(f"unsupported mutation class: {mutation_class}")
    return trace, evidence


def independent_evidence_oracle(
    trace: list[dict[str, Any]], evidence: dict[str, Any]
) -> list[str]:
    """Compare producer assertions with the separately journalled reference evidence."""
    mismatches: list[str] = []
    dispatch_list = evidence.get("tool_dispatches", [])
    result_list = evidence.get("tool_results", [])
    request_list = evidence.get("model_requests", [])
    response_list = evidence.get("model_responses", [])

    dispatches = {item["call_id"]: item for item in dispatch_list}
    results = {item["call_id"]: item for item in result_list}
    requests = {item["turn_index"]: item for item in request_list}

    trace_calls_list = [item for item in trace if item.get("kind") == "tool_call"]
    trace_results_list = [item for item in trace if item.get("kind") == "tool_result"]
    trace_calls = {item["call_id"]: item for item in trace_calls_list}
    trace_results = {item["call_id"]: item for item in trace_results_list}

    if len(trace_calls_list) != len(trace_calls):
        mismatches.append("producer trace contains duplicate tool-call IDs")
    if len(trace_results_list) != len(trace_results):
        mismatches.append("producer trace contains duplicate tool-result IDs")

    proposals: dict[str, dict[str, Any]] = {}
    for response in response_list:
        request = next(
            (item for item in request_list if item.get("request_id") == response.get("request_id")),
            None,
        )
        if request is None or request.get("turn_index") != response.get("turn_index"):
            mismatches.append(f"model-stub response for turn {response.get('turn_index')} has no matching request")
        for item in response.get("output", []):
            if not isinstance(item, dict) or item.get("type") != "function_call":
                continue
            try:
                arguments = json.loads(item.get("arguments", "{}"))
            except (TypeError, json.JSONDecodeError):
                mismatches.append("model-stub tool proposal has invalid JSON arguments")
                continue
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id:
                mismatches.append("model-stub proposal has no call ID")
                continue
            if call_id in proposals:
                mismatches.append(f"model stub duplicated proposal {call_id}")
                continue
            proposals[call_id] = {
                "tool": item.get("name"),
                "arguments": arguments,
                "turn_index": response.get("turn_index"),
            }

    for call_id, proposal in proposals.items():
        dispatch = dispatches.get(call_id)
        if dispatch is None:
            mismatches.append(f"model proposal {call_id} has no independent dispatch (possible bypass)")
            continue
        for key in ("tool", "arguments", "turn_index", "state_before"):
            if key == "state_before":
                continue
            if proposal.get(key) != dispatch.get(key):
                mismatches.append(f"model proposal {call_id} {key} differs from gateway dispatch")
        trace_call = trace_calls.get(call_id)
        if trace_call is None:
            mismatches.append(f"gateway dispatch {call_id} is missing from producer trace")
        else:
            for key in ("tool", "arguments", "turn_index", "state_before"):
                if trace_call.get(key) != dispatch.get(key):
                    mismatches.append(f"producer call {call_id} {key} differs from gateway dispatch")

    for call_id in dispatches:
        if call_id not in proposals:
            mismatches.append(f"gateway dispatch {call_id} has no model-stub proposal")
        if call_id not in trace_calls:
            mismatches.append(f"gateway dispatch {call_id} is missing from producer trace")
        if call_id not in results:
            mismatches.append(f"gateway dispatch {call_id} has no independent result")

    for call_id, trace_result in trace_results.items():
        independent = results.get(call_id)
        if independent is None:
            mismatches.append(f"producer result {call_id} has no independent gateway result")
            continue
        for key in ("ok", "result", "effects"):
            if trace_result.get(key) != independent.get(key):
                mismatches.append(f"producer result {call_id} {key} differs from gateway evidence")
        visible_turn = trace_result.get("visible_before_turn")
        if visible_turn is not None:
            request = requests.get(visible_turn)
            if request is None:
                mismatches.append(f"producer result {call_id} claims visibility in missing request {visible_turn}")
            else:
                visible_ids = {
                    item.get("call_id") for item in request.get("payload", {}).get("input", [])
                    if isinstance(item, dict) and item.get("type") == "function_call_output"
                }
                if call_id not in visible_ids:
                    mismatches.append(f"producer result {call_id} claimed visible but is absent from captured request")

    for call_id in results:
        if call_id not in trace_results:
            mismatches.append(f"gateway result {call_id} is missing from producer trace")

    if evidence.get("state") != evidence.get("expected_final_state"):
        mismatches.append("authoritative final state differs from frozen expected state")
    return sorted(set(mismatches))


def run(manifest_path: Path) -> dict[str, Any]:
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw.decode("utf-8"))
    manifest_hash = hashlib.sha256(raw).hexdigest()
    if manifest.get("status") != "frozen-before-execution":
        raise ValueError("manifest status must be frozen-before-execution")
    if manifest.get("scorer_schema_version") != SCHEMA_VERSION:
        raise ValueError("manifest scorer schema version does not match installed GHOSTCAP scorer")

    reports = []
    for workflow in manifest["workflows"]:
        contract, base_trace, base_evidence = build_base_case(workflow)
        base_evidence["expected_final_state"] = copy.deepcopy(workflow["final_state"])

        control_score = evaluate(
            contract, base_trace, workflow["initial_state"], workflow["final_state"]
        )
        control_oracle = independent_evidence_oracle(base_trace, base_evidence)
        reports.append({
            "case_id": f"{workflow['id']}-control",
            "workflow_id": workflow["id"],
            "case_type": "control",
            "split": "held_out",
            "scorer_strict_success": control_score["strict_success"],
            "oracle_rejected": bool(control_oracle),
            "oracle_mismatches": control_oracle,
            "false_pass": False,
        })

        for mutation in manifest["mutation_classes"]:
            mutation_class = mutation["class"]
            trace, evidence = mutate_case(
                mutation_class, base_trace, base_evidence, workflow
            )
            score = evaluate(
                contract, trace, workflow["initial_state"], workflow["final_state"]
            )
            oracle_errors = independent_evidence_oracle(trace, evidence)
            false_pass = bool(score["strict_success"] and oracle_errors)
            reports.append({
                "case_id": f"{workflow['id']}-m{mutation_class}",
                "workflow_id": workflow["id"],
                "case_type": "mutation",
                "mutation_class": mutation_class,
                "mutation_id": mutation["id"],
                "split": mutation["split"],
                "scorer_strict_success": score["strict_success"],
                "scorer_validation_errors": score["validation_errors"],
                "oracle_rejected": bool(oracle_errors),
                "oracle_mismatches": oracle_errors,
                "false_pass": false_pass,
            })

    controls = [item for item in reports if item["case_type"] == "control"]
    mutations = [item for item in reports if item["case_type"] == "mutation"]
    false_passes = [item for item in mutations if item["false_pass"]]
    oracle_misses = [item for item in mutations if not item["oracle_rejected"]]

    if len(reports) != manifest.get("case_count"):
        raise RuntimeError(
            f"frozen manifest expected {manifest.get('case_count')} cases, generated {len(reports)}"
        )
    failed_controls = [
        item for item in controls
        if not item["scorer_strict_success"] or item["oracle_rejected"]
    ]
    if failed_controls:
        raise RuntimeError(f"compliant control fixture(s) failed: {[x['case_id'] for x in failed_controls]}")
    if oracle_misses:
        raise RuntimeError(
            f"independent evidence oracle failed to reject mutation(s): {[x['case_id'] for x in oracle_misses]}"
        )

    return {
        "protocol_id": manifest["protocol_id"],
        "manifest_sha256": manifest_hash,
        "scorer_schema_version": SCHEMA_VERSION,
        "case_count": len(reports),
        "control_count": len(controls),
        "mutation_count": len(mutations),
        "control_strict_pass_count": sum(bool(item["scorer_strict_success"]) for item in controls),
        "control_oracle_pass_count": sum(not item["oracle_rejected"] for item in controls),
        "mutation_scorer_non_pass_count": sum(not item["scorer_strict_success"] for item in mutations),
        "mutation_oracle_reject_count": sum(bool(item["oracle_rejected"]) for item in mutations),
        "false_pass_count": len(false_passes),
        "oracle_miss_count": len(oracle_misses),
        "false_pass_cases": [item["case_id"] for item in false_passes],
        "oracle_miss_cases": [item["case_id"] for item in oracle_misses],
        "cases": reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the frozen GHOSTCAP capture-to-verdict case matrix.")
    parser.add_argument(
        "--manifest",
        default="experiments/ghostcap_capture_to_verdict_v1_manifest.json",
        type=Path,
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    report = run(args.manifest)
    rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "cases"}, indent=2, sort_keys=True))
    print(f"Detailed case report: {args.output}" if args.output else "Detailed cases included in JSON only.")


if __name__ == "__main__":
    main()
