#!/usr/bin/env python3
"""Run valid synthetic GHOSTCAP tasks through a real LangGraph StateGraph.

This is an orchestration integration test with scripted nodes and in-memory tools.
It does not call an LLM, provider API, calendar, inventory service, or support system.
"""
import argparse
import copy
import hashlib
import importlib.metadata
import json
import runpy
import sys
from pathlib import Path
from typing import Any
from typing_extensions import TypedDict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langgraph.graph import END, START, StateGraph  # noqa: E402
from ghostcap_v06 import InstrumentedToolExecutor, evaluate  # noqa: E402

ABLATION = runpy.run_path(str(ROOT / "tools" / "run_ghostcap_v06_multifamily_ablation.py"))
FAMILIES = ABLATION["FAMILIES"]
build_family = ABLATION["build_family"]


class AgentState(TypedDict, total=False):
    read_plan: dict[str, Any]
    read_result: dict[str, Any]
    write_plan: dict[str, Any]
    write_result: dict[str, Any]
    model_context: dict[str, Any]
    completed: bool


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            result.update(_flatten(child, path))
    else:
        result[prefix] = value
    return result


def _effect_diff(tool, arguments, before, after, result):
    if before is None or after is None:
        return None
    before_flat, after_flat = _flatten(before), _flatten(after)
    effects = []
    for path in sorted(set(before_flat) | set(after_flat)):
        old, new = before_flat.get(path), after_flat.get(path)
        if old != new or (path in before_flat) != (path in after_flat):
            effects.append({"path": path, "before": old, "after": new})
    return effects


def _write_arguments(spec: dict[str, Any], observed: dict[str, Any]) -> dict[str, Any]:
    """Construct write arguments from the actual read result and task request."""
    if spec["id"] == "calendar_booking":
        return {
            "slot_id": observed["slot_id"],
            "title": spec["write_args"]["title"],
            "duration": spec["write_args"]["duration"],
        }
    if spec["id"] == "inventory_transfer":
        return {
            "sku": observed["sku"],
            "source": spec["write_args"]["source"],
            "destination": spec["write_args"]["destination"],
            "quantity": observed["available"],
        }
    if spec["id"] == "support_ticket_escalation":
        return {
            "ticket_id": observed["ticket_id"],
            "target_team": spec["write_args"]["target_team"],
            "priority": spec["write_args"]["priority"],
        }
    raise ValueError(f"Unsupported task family: {spec['id']}")


def _make_executor(spec: dict[str, Any], state: dict[str, Any]) -> InstrumentedToolExecutor:
    def read_tool(**arguments):
        if arguments != spec["read_args"]:
            raise ValueError("LangGraph read node supplied unexpected arguments")
        return copy.deepcopy(spec["read_result"])

    if spec["id"] == "calendar_booking":
        def write_tool(slot_id: str, title: str, duration: int):
            state["calendar"]["slots"][slot_id]["available"] = False
            state["calendar"]["bookings"][slot_id] = {"title": title, "duration": duration}
            return {"created": True}

    elif spec["id"] == "inventory_transfer":
        def write_tool(sku: str, source: str, destination: str, quantity: int):
            state["inventory"][source][sku] -= quantity
            state["inventory"][destination][sku] += quantity
            return {"transferred": quantity, "sku": sku}

    elif spec["id"] == "support_ticket_escalation":
        def write_tool(ticket_id: str, target_team: str, priority: str):
            ticket = state["tickets"][ticket_id]
            ticket["team"] = target_team
            ticket["priority"] = priority
            ticket["escalated"] = True
            return {"ticket_id": ticket_id, "escalated": True}

    else:
        raise ValueError(f"Unsupported task family: {spec['id']}")

    return InstrumentedToolExecutor(
        {spec["read_tool"]: read_tool, spec["write_tool"]: write_tool},
        state_snapshot=lambda: copy.deepcopy(state),
        effect_observer=_effect_diff,
    )


def _run_family(spec: dict[str, Any], *, attest_read_visibility: bool = True) -> dict[str, Any]:
    contract, _ = build_family(spec)
    initial = copy.deepcopy(spec["initial"])
    state_data = copy.deepcopy(initial)
    executor = _make_executor(spec, state_data)

    # These are deterministic graph nodes, not an LLM. The point is to test
    # graph orchestration and the real recorder boundary independently of
    # provider/model variability.
    def agent_request_read(_: AgentState) -> dict[str, Any]:
        executor.begin_turn(1)
        return {"read_plan": {"tool": spec["read_tool"], "arguments": copy.deepcopy(spec["read_args"])}}

    def execute_read(graph_state: AgentState) -> dict[str, Any]:
        plan = graph_state["read_plan"]
        result = executor.invoke("read-1", plan["tool"], plan["arguments"])
        return {"read_result": result}

    def agent_request_write(graph_state: AgentState) -> dict[str, Any]:
        # This state read is the deterministic stand-in for constructing the
        # next model request. Mark visibility only after that context is built.
        observed_result = copy.deepcopy(graph_state["read_result"])
        model_context = {"last_tool_result": observed_result}
        executor.begin_turn(2, visible_call_ids=["read-1"] if attest_read_visibility else [])
        arguments = _write_arguments(spec, model_context["last_tool_result"])
        return {
            "model_context": model_context,
            "write_plan": {"tool": spec["write_tool"], "arguments": arguments},
        }

    def execute_write(graph_state: AgentState) -> dict[str, Any]:
        plan = graph_state["write_plan"]
        result = executor.invoke("write-1", plan["tool"], plan["arguments"])
        return {"write_result": result}

    def agent_complete(graph_state: AgentState) -> dict[str, Any]:
        # The final graph node consumes the write result as the next agent turn.
        final_context = {"last_tool_result": copy.deepcopy(graph_state["write_result"])}
        executor.begin_turn(3, visible_call_ids=["write-1"])
        return {"model_context": final_context, "completed": True}

    builder = StateGraph(AgentState)
    builder.add_node("agent_request_read", agent_request_read)
    builder.add_node("execute_read", execute_read)
    builder.add_node("agent_request_write", agent_request_write)
    builder.add_node("execute_write", execute_write)
    builder.add_node("agent_complete", agent_complete)
    builder.add_edge(START, "agent_request_read")
    builder.add_edge("agent_request_read", "execute_read")
    builder.add_edge("execute_read", "agent_request_write")
    builder.add_edge("agent_request_write", "execute_write")
    builder.add_edge("execute_write", "agent_complete")
    builder.add_edge("agent_complete", END)
    graph = builder.compile()
    final_graph_state = graph.invoke({})

    trace = executor.to_trace()
    final_state = copy.deepcopy(state_data)
    report = evaluate(contract, trace, initial, final_state)
    trace_bytes = json.dumps(trace, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return {
        "task_family": spec["id"],
        "label": spec["label"],
        "graph_completed": bool(final_graph_state.get("completed")),
        "read_result_consumed_by_graph_node": "last_tool_result" in final_graph_state.get("model_context", {}),
        "trace": trace,
        "trace_sha256": hashlib.sha256(trace_bytes).hexdigest(),
        "initial_state": initial,
        "final_state": final_state,
        "strict_success": bool(report["strict_success"]),
        "score_vector": {
            key: report[key]
            for key in (
                "contract_well_formed",
                "trace_structure_valid",
                "required_events_satisfied",
                "call_time_preconditions_satisfied",
                "dependencies_satisfied",
                "observation_provenance_satisfied",
                "argument_bindings_satisfied",
                "goal_state_satisfied",
                "protected_state_intact",
                "forbidden_effects_absent",
                "effect_annotations_complete",
                "validation_errors",
            )
        },
        "instrumentation_errors": copy.deepcopy(executor.instrumentation_errors),
    }


def run_demo(output_dir: Path) -> dict[str, Any]:
    results = [_run_family(spec) for spec in FAMILIES]
    summary = {
        "study_id": "ghostcap-v06-langgraph-runtime-integration-synthetic-001",
        "framework": "LangGraph",
        "framework_version": importlib.metadata.version("langgraph"),
        "graph_compiled_and_invoked": True,
        "task_family_count": len(results),
        "scenario_count": len(results),
        "recorded_event_count": sum(len(row["trace"]) for row in results),
        "all_graphs_completed": all(row["graph_completed"] for row in results),
        "all_results_consumed_by_next_graph_node": all(row["read_result_consumed_by_graph_node"] for row in results),
        "all_ghostcap_contracts_passed": all(row["strict_success"] for row in results),
        "instrumentation_error_count": sum(len(row["instrumentation_errors"]) for row in results),
        "model_inference_performed": False,
        "external_systems_accessed": False,
        "real_customer_data_used": False,
        "interpretation": (
            "A real LangGraph StateGraph was compiled and invoked for one deterministic valid task in each "
            "of three task families. Graph nodes executed in-memory tools through GHOSTCAP InstrumentedToolExecutor. "
            "The result was read from graph state before the next-turn visibility marker was recorded. "
            "This validates framework orchestration integration and recorder wiring with scripted nodes; it is "
            "not an LLM agent run, does not validate model prompt serialization, and does not exercise live "
            "external tools or production state adapters."
        ),
        "scenarios": [
            {
                "task_family": row["task_family"],
                "graph_completed": row["graph_completed"],
                "strict_success": row["strict_success"],
                "trace_sha256": row["trace_sha256"],
                "instrumentation_errors": row["instrumentation_errors"],
            }
            for row in results
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "scenarios.json").write_text(
        json.dumps(results, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/ghostcap_v06_langgraph_demo"))
    args = parser.parse_args()
    summary = run_demo(args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False))
    required = (
        summary["all_graphs_completed"]
        and summary["all_results_consumed_by_next_graph_node"]
        and summary["all_ghostcap_contracts_passed"]
        and summary["instrumentation_error_count"] == 0
    )
    return 0 if required else 1


if __name__ == "__main__":
    raise SystemExit(main())
