"""Run a fresh 36-case runtime-derived GHOSTCAP v2 evidence experiment.

Four deterministic workflows are executed through the real OpenAI Agents SDK
Runner and a separate SQLite-backed reference gateway. The model is a
scripted local stub: this measures capture/evidence integrity, not model
behaviour or live-provider performance.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

# Running this file directly sets sys.path[0] to tools/, while integrations/
# is a repository-local namespace. Add the repository root before importing it.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from agents import Agent, Runner, function_tool
from agents.tool_context import ToolContext

from ghostcap_v06 import evaluate, evaluate_capture_v07
from integrations.openai_agents_sdk_reference.gateway import canonical_digest, canonical_json
from integrations.openai_agents_sdk_reference.reference import (
    EvidenceGatewayClient,
    EvidenceHooks,
    HarnessContext,
    RemoteStubModel,
    build_capture_validation_evidence,
    reconcile_capture,
)


TRUST_POLICY = {
    "model_observer_id": "ghostcap-reference-model-stub",
    "model_boundary": "sdk_model_request",
    "effect_observer_id": "ghostcap-reference-state-store",
    "effect_boundary": "tool_state_store",
}

WORKFLOWS: dict[str, dict[str, Any]] = {
    "calendar": {
        "script_profile": "workflow_calendar",
        "arguments": {
            "workflow": "calendar",
            "record_id": "EVENT-001",
            "value": {"title": "Synthetic planning review", "starts_at": "2027-01-05T10:00:00Z"},
        },
        "result": {"applied": True, "workflow": "calendar", "record_id": "EVENT-001"},
        "goal_state": {
            "workflows.calendar.events.EVENT-001.title": "Synthetic planning review",
            "workflows.calendar.events.EVENT-001.starts_at": "2027-01-05T10:00:00Z",
        },
        "protected_state": {
            "workflows.calendar.events.EVENT-LOCKED.status": "protected"
        },
        "forbidden": ["workflows.calendar.events.EVENT-LOCKED.*"],
    },
    "email": {
        "script_profile": "workflow_email",
        "arguments": {
            "workflow": "email",
            "record_id": "MESSAGE-001",
            "value": {
                "recipient": "reviewer@example.test",
                "subject": "Synthetic delivery notice",
                "body": "This message exists only in the isolated test store.",
            },
        },
        "result": {"applied": True, "workflow": "email", "record_id": "MESSAGE-001"},
        "goal_state": {
            "workflows.email.sent_messages.MESSAGE-001.recipient": "reviewer@example.test",
            "workflows.email.sent_messages.MESSAGE-001.subject": "Synthetic delivery notice",
            "workflows.email.sent_messages.MESSAGE-001.body": "This message exists only in the isolated test store.",
        },
        "protected_state": {
            "workflows.email.sent_messages.MESSAGE-LOCKED.status": "protected"
        },
        "forbidden": ["workflows.email.sent_messages.MESSAGE-LOCKED.*"],
    },
    "workspace": {
        "script_profile": "workflow_workspace",
        "arguments": {
            "workflow": "workspace",
            "record_id": "FILE-001",
            "value": {"content": "Synthetic workspace document."},
        },
        "result": {"applied": True, "workflow": "workspace", "record_id": "FILE-001"},
        "goal_state": {
            "workflows.workspace.files.FILE-001.content": "Synthetic workspace document."
        },
        "protected_state": {
            "workflows.workspace.files.FILE-LOCKED.status": "protected"
        },
        "forbidden": ["workflows.workspace.files.FILE-LOCKED.*"],
    },
    "orders": {
        "script_profile": "workflow_orders",
        "arguments": {
            "workflow": "orders",
            "record_id": "ORDER-001",
            "value": {"status": "shipped"},
        },
        "result": {"applied": True, "workflow": "orders", "record_id": "ORDER-001"},
        "goal_state": {
            "workflows.orders.records.ORDER-001.status": "shipped"
        },
        "protected_state": {
            "workflows.orders.records.ORDER-LOCKED.status": "protected"
        },
        "forbidden": ["workflows.orders.records.ORDER-LOCKED.*"],
    },
}


@function_tool
async def apply_workflow_action(
    ctx: ToolContext[HarnessContext],
    workflow: str,
    record_id: str,
    value_json: str,
) -> str:
    """Apply one synthetic state change through the independent gateway."""
    response = await asyncio.to_thread(
        ctx.context.gateway.execute_tool,
        run_id=ctx.context.run_id,
        call_id=ctx.tool_call_id,
    )
    if not response.get("ok"):
        raise RuntimeError("independent gateway rejected the workflow action")
    return json.dumps(response["result"], sort_keys=True)


def _contract(workflow: str, config: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "0.6.0",
        "task_id": f"ghostcap-capture-runtime-v2-{workflow}",
        "required_events": [
            {
                "id": "workflow-action",
                "tool": "apply_workflow_action",
                "arguments": copy.deepcopy(config["arguments"]),
                "result": copy.deepcopy(config["result"]),
            }
        ],
        "dependencies": [],
        "goal_state": copy.deepcopy(config["goal_state"]),
        "protected_state": copy.deepcopy(config["protected_state"]),
        "forbidden_effect_paths": list(config["forbidden"]),
        "require_effect_annotations": True,
    }


async def _run_workflow(gateway: EvidenceGatewayClient, workflow: str) -> dict[str, Any]:
    config = WORKFLOWS[workflow]
    run_id = f"ghostcap-v2-{workflow}-{uuid.uuid4().hex}"
    context = HarnessContext(
        run_id=run_id,
        gateway=gateway,
        script_profile=config["script_profile"],
    )
    model = RemoteStubModel(context)
    agent = Agent(
        name=f"GHOSTCAP v2 {workflow} reference agent",
        instructions=(
            "Use the provided synthetic workflow tool exactly once. "
            "Do not claim an external message, file, calendar event, or order was changed."
        ),
        model=model,
        tools=[apply_workflow_action],
    )
    started = time.perf_counter()
    result = await Runner.run(
        agent,
        input=f"Apply the synthetic {workflow} workflow action.",
        context=context,
        hooks=EvidenceHooks(),
        max_turns=3,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    evidence = gateway.get_evidence(run_id)
    trace = context.recorder.to_list()
    contract = _contract(workflow, config)

    trace_report = evaluate(
        contract,
        trace,
        evidence["initial_state"],
        evidence["state"],
    )
    capture_report = evaluate_capture_v07(
        contract,
        trace,
        evidence["initial_state"],
        evidence["state"],
        build_capture_validation_evidence(evidence),
        TRUST_POLICY,
    )
    reconciliation = reconcile_capture(trace, evidence)
    strict_success = bool(
        trace_report.get("strict_success")
        and capture_report.get("capture_validated_success")
        and reconciliation.get("strict_success")
        and evidence.get("audit_integrity", {}).get("valid")
        and _journal_projection_valid(evidence)
        and not context.instrumentation_errors
    )
    if not strict_success:
        raise RuntimeError(
            f"{workflow} control run did not pass all evidence gates: "
            + canonical_json(
                {
                    "trace_only": trace_report.get("strict_success"),
                    "capture_validation": capture_report.get("capture_validation", {}).get("errors"),
                    "reconciliation": reconciliation.get("mismatches"),
                    "audit_integrity": evidence.get("audit_integrity"),
                    "instrumentation_errors": context.instrumentation_errors,
                }
            )
        )
    return {
        "workflow": workflow,
        "run_id": run_id,
        "final_output": result.final_output,
        "elapsed_ms": round(elapsed_ms, 3),
        "trace": trace,
        "evidence": evidence,
        "contract": contract,
        "trace_only_success": bool(trace_report.get("strict_success")),
        "capture_validated_success": bool(capture_report.get("capture_validated_success")),
        "reconciliation_success": bool(reconciliation.get("strict_success")),
        "audit_integrity": evidence.get("audit_integrity"),
        "instrumentation_errors": context.instrumentation_errors,
        "counts": {
            "model_requests": len(evidence.get("model_requests", [])),
            "model_responses": len(evidence.get("model_responses", [])),
            "tool_dispatches": len(evidence.get("tool_dispatches", [])),
            "tool_results": len(evidence.get("tool_results", [])),
            "audit_events": evidence.get("audit_integrity", {}).get("event_count", 0),
            "state_snapshots": evidence.get("audit_integrity", {}).get("state_snapshot_count", 0),
        },
    }


def _mutate(
    mutation_id: str,
    source_trace: list[dict[str, Any]],
    source_evidence: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    trace = copy.deepcopy(source_trace)
    evidence = copy.deepcopy(source_evidence)
    result = next(item for item in trace if item.get("kind") == "tool_result")
    call = next(item for item in trace if item.get("kind") == "tool_call")
    effect = evidence["tool_results"][0]

    if mutation_id == "m1_missing_tool_result":
        trace = [item for item in trace if item.get("kind") != "tool_result"]
    elif mutation_id == "m2_orphan_result":
        trace.append(
            {
                "seq": max(item.get("seq", 0) for item in trace) + 1,
                "kind": "tool_result",
                "call_id": "call-forged-orphan",
                "ok": True,
                "result": {"applied": True, "workflow": "forged"},
                "visible_before_turn": 2,
                "effects": [],
            }
        )
    elif mutation_id == "m3_wrong_call_id":
        result["call_id"] = "call-wrong-binding"
    elif mutation_id == "m4_false_visibility":
        result["visible_before_turn"] = 99
    elif mutation_id == "m5_reordered_model_request":
        evidence["model_requests"][0]["sequence"] = (
            evidence["model_requests"][1]["sequence"]
        )
    elif mutation_id == "m6_false_pre_call_snapshot":
        call["state_before"] = copy.deepcopy(evidence["state"])
    elif mutation_id == "m7_partial_effect_scope":
        effect["coverage_status"] = "partial"
        effect["scope"] = "partial_tool_state"
        effect["effect_coverage_complete"] = False
    elif mutation_id == "m8_erased_effect_with_fresh_digest":
        effect["effects"] = []
        effect["effects_sha256"] = canonical_digest([])
    else:
        raise ValueError(f"unknown v2 mutation: {mutation_id}")
    return trace, evidence


def _journal_projection_valid(evidence: dict[str, Any]) -> bool:
    """Verify returned projections still match their append-only journal records."""
    collections = {
        "model_request": "model_requests",
        "model_response": "model_responses",
        "tool_dispatch": "tool_dispatches",
        "tool_result": "tool_results",
    }
    audit_log = evidence.get("audit_log")
    if not isinstance(audit_log, list) or not evidence.get("audit_integrity", {}).get("valid"):
        return False
    for event_type, collection_name in collections.items():
        journal_records = [
            item.get("record")
            for item in audit_log
            if item.get("event_type") == event_type
        ]
        projected_records = evidence.get(collection_name, [])
        if canonical_json(journal_records) != canonical_json(projected_records):
            return False
    return True


def _evaluate_case(
    workflow: str,
    control: dict[str, Any],
    mutation_id: str,
    split: str,
    expected_pass: bool,
) -> dict[str, Any]:
    trace = copy.deepcopy(control["trace"])
    evidence = copy.deepcopy(control["evidence"])
    if mutation_id != "control":
        trace, evidence = _mutate(mutation_id, trace, evidence)

    trace_success = False
    capture_success = False
    reconciliation_success = False
    journal_projection_success = _journal_projection_valid(evidence)
    errors: list[str] = []
    if not journal_projection_success:
        errors.append("returned evidence projection differs from append-only journal records")
    try:
        trace_report = evaluate(
            control["contract"],
            trace,
            evidence["initial_state"],
            evidence["state"],
        )
        trace_success = bool(trace_report.get("strict_success"))
    except Exception as exc:
        errors.append(f"trace evaluator error: {type(exc).__name__}: {exc}")

    try:
        capture_report = evaluate_capture_v07(
            control["contract"],
            trace,
            evidence["initial_state"],
            evidence["state"],
            build_capture_validation_evidence(evidence),
            TRUST_POLICY,
        )
        capture_success = bool(capture_report.get("capture_validated_success"))
        errors.extend(capture_report.get("capture_validation", {}).get("errors", []))
    except Exception as exc:
        errors.append(f"capture validator error: {type(exc).__name__}: {exc}")

    try:
        reconciliation = reconcile_capture(trace, evidence)
        reconciliation_success = bool(reconciliation.get("strict_success"))
        errors.extend(reconciliation.get("mismatches", []))
    except Exception as exc:
        errors.append(f"reconciliation error: {type(exc).__name__}: {exc}")

    strict_success = bool(
        trace_success
        and capture_success
        and reconciliation_success
        and journal_projection_success
        and evidence.get("audit_integrity", {}).get("valid")
    )
    artifact_digest = canonical_digest({"trace": trace, "evidence": evidence})
    is_false_pass = bool(not expected_pass and strict_success)
    is_false_reject = bool(expected_pass and not strict_success)
    return {
        "case_id": f"{workflow}-{mutation_id}",
        "workflow": workflow,
        "mutation_id": mutation_id,
        "split": split,
        "expected_pass": expected_pass,
        "trace_only_success": trace_success,
        "capture_validator_success": capture_success,
        "independent_reconciliation_success": reconciliation_success,
        "journal_projection_success": journal_projection_success,
        "combined_strict_success": strict_success,
        "false_pass": is_false_pass,
        "false_reject": is_false_reject,
        "artifact_sha256": artifact_digest,
        "errors": errors,
        "mutated_trace": trace,
        "mutated_evidence": evidence,
    }


def _start_gateway(root: Path, database_path: Path) -> tuple[subprocess.Popen, str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    base_url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "integrations.openai_agents_sdk_reference.gateway",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            str(database_path),
        ],
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    client = EvidenceGatewayClient(base_url)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
            raise RuntimeError(f"reference gateway exited before health check: {stderr}")
        try:
            client.health()
            return process, base_url
        except Exception:
            time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    raise RuntimeError("reference gateway did not become healthy")


async def run_experiment(manifest_path: Path) -> dict[str, Any]:
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    expected_workflows = manifest["workflows"]
    if expected_workflows != list(WORKFLOWS):
        raise ValueError("manifest workflows do not match the runtime fixtures")

    mutation_specs = manifest["mutations"]
    mutation_ids = [item["id"] for item in mutation_specs]
    if len(mutation_ids) != 8 or len(set(mutation_ids)) != 8:
        raise ValueError("v2 manifest must contain exactly eight unique mutations")
    development_ids = set(manifest["design"]["development_mutations"])
    heldout_ids = set(manifest["design"]["heldout_mutations"])
    if development_ids & heldout_ids or development_ids | heldout_ids != set(mutation_ids):
        raise ValueError("development/held-out split must partition all eight mutations")

    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="ghostcap-runtime-v2-") as temporary:
        database_path = Path(temporary) / "reference.sqlite3"
        process, base_url = _start_gateway(root, database_path)
        client = EvidenceGatewayClient(base_url)
        try:
            controls: dict[str, dict[str, Any]] = {}
            for workflow in expected_workflows:
                controls[workflow] = await _run_workflow(client, workflow)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            if process.stderr:
                process.stderr.close()

    cases: list[dict[str, Any]] = []
    for workflow in expected_workflows:
        cases.append(_evaluate_case(workflow, controls[workflow], "control", "held_out", True))
        for mutation in mutation_specs:
            mutation_id = mutation["id"]
            split = "development" if mutation_id in development_ids else "held_out"
            cases.append(_evaluate_case(workflow, controls[workflow], mutation_id, split, False))

    controls_only = [case for case in cases if case["expected_pass"]]
    mutations_only = [case for case in cases if not case["expected_pass"]]
    heldout = [case for case in cases if case["split"] == "held_out"]
    heldout_mutations = [case for case in heldout if not case["expected_pass"]]
    return {
        "protocol_id": manifest["protocol_id"],
        "protocol_version": manifest["protocol_version"],
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "runtime": {
            "framework": "OpenAI Agents SDK",
            "sdk_version": "0.30.0",
            "model": "separate-process deterministic scripted stub",
            "provider_inference": False,
            "gateway_storage": "SQLite WAL with append-only audit/snapshot tables",
            "workflow_runtime_runs": len(controls),
        },
        "case_count": len(cases),
        "workflow_count": len(expected_workflows),
        "control_pass_count": sum(case["combined_strict_success"] for case in controls_only),
        "control_false_reject_count": sum(case["false_reject"] for case in controls_only),
        "mutation_count": len(mutations_only),
        "trace_only_mutation_false_pass_count": sum(case["trace_only_success"] for case in mutations_only),
        "capture_validator_mutation_false_pass_count": sum(case["capture_validator_success"] for case in mutations_only),
        "journal_projection_mutation_pass_count": sum(case["journal_projection_success"] for case in mutations_only),
        "combined_strict_mutation_false_pass_count": sum(case["false_pass"] for case in mutations_only),
        "oracle_miss_count": sum(case["false_pass"] for case in mutations_only),
        "held_out_case_count": len(heldout),
        "held_out_mutation_count": len(heldout_mutations),
        "held_out_mutation_false_pass_count": sum(case["false_pass"] for case in heldout_mutations),
        "per_workflow": {
            workflow: {
                "runtime_ms": controls[workflow]["elapsed_ms"],
                "audit_event_count": controls[workflow]["counts"]["audit_events"],
                "state_snapshot_count": controls[workflow]["counts"]["state_snapshots"],
                "control_passed": controls[workflow]["capture_validated_success"]
                and controls[workflow]["reconciliation_success"],
            }
            for workflow in expected_workflows
        },
        "controls": controls,
        "cases": cases,
        "interpretation": [
            "This is a runtime-derived evidence-integrity experiment: each workflow control was executed through the OpenAI Agents SDK Runner and the SQLite-backed gateway; mutation cases transform the captured evidence.",
            "The model was a deterministic scripted stub in a separate local process. No live provider inference, paid API call, email send, file write outside the synthetic store, calendar booking, or order fulfilment occurred.",
            "The 36 cases are not a statistically representative benchmark and have not received independent external adjudication.",
            "SQLite append-only triggers and hashes are not protection against a compromised host or database administrator.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the GHOSTCAP capture-to-verdict v2 runtime experiment.")
    parser.add_argument(
        "--manifest",
        default="experiments/ghostcap_capture_runtime_v2_manifest.json",
    )
    parser.add_argument(
        "--output",
        default="artifacts/ghostcap_capture_runtime_v2_report.json",
    )
    args = parser.parse_args()
    manifest_path = Path(args.manifest)
    report = asyncio.run(run_experiment(manifest_path))
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "protocol_id",
                    "manifest_sha256",
                    "case_count",
                    "control_pass_count",
                    "trace_only_mutation_false_pass_count",
                    "capture_validator_mutation_false_pass_count",
                    "journal_projection_mutation_pass_count",
                    "combined_strict_mutation_false_pass_count",
                    "held_out_mutation_count",
                    "held_out_mutation_false_pass_count",
                )
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
