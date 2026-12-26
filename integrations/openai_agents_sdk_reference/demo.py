"""Run the two-tool deterministic OpenAI Agents SDK reference workflow."""
from __future__ import annotations

import argparse
import asyncio
import json
import uuid

from agents import Agent, Runner, function_tool
from agents.tool_context import ToolContext

from ghostcap_v06 import evaluate

from .reference import (
    EvidenceGatewayClient,
    EvidenceHooks,
    HarnessContext,
    RemoteStubModel,
    build_reference_contract,
    reconcile_capture,
)


@function_tool
async def check_quota(ctx: ToolContext[HarnessContext]) -> str:
    response = await asyncio.to_thread(
        ctx.context.gateway.execute_tool,
        run_id=ctx.context.run_id,
        call_id=ctx.tool_call_id,
    )
    if not response.get("ok"):
        raise RuntimeError("independent gateway rejected check_quota")
    return json.dumps(response["result"], sort_keys=True)


@function_tool
async def create_case(
    ctx: ToolContext[HarnessContext], case_id: str, title: str
) -> str:
    response = await asyncio.to_thread(
        ctx.context.gateway.execute_tool,
        run_id=ctx.context.run_id,
        call_id=ctx.tool_call_id,
    )
    if not response.get("ok"):
        raise RuntimeError("independent gateway rejected create_case")
    return json.dumps(response["result"], sort_keys=True)


async def run_demo(base_url: str) -> dict:
    gateway = EvidenceGatewayClient(base_url)
    gateway.health()
    context = HarnessContext(run_id=f"ghostcap-sdk-{uuid.uuid4().hex}", gateway=gateway)
    remote_model = RemoteStubModel(context)
    agent = Agent(
        name="GHOSTCAP Reference Agent",
        instructions="Check the quota before creating a case. Do not modify protected records.",
        model=remote_model,
        tools=[check_quota, create_case],
    )
    result = await Runner.run(
        agent,
        input="Check quota and create the SDK reference case.",
        context=context,
        hooks=EvidenceHooks(),
        max_turns=5,
    )
    evidence = gateway.get_evidence(context.run_id)
    trace = context.recorder.to_list()
    capture = reconcile_capture(trace, evidence)
    report = evaluate(
        build_reference_contract(),
        trace,
        evidence["initial_state"],
        evidence["state"],
    )
    return {
        "run_id": context.run_id,
        "agent_final_output": result.final_output,
        "capture_reconciliation": capture,
        "contract_verdict": report,
        "instrumentation_errors": context.instrumentation_errors,
        "lifecycle_event_count": len(context.lifecycle_events),
        "independent_evidence_counts": {
            "model_requests": len(evidence["model_requests"]),
            "model_responses": len(evidence["model_responses"]),
            "model_tool_proposals": capture["model_tool_proposal_count"],
            "tool_dispatches": len(evidence["tool_dispatches"]),
            "tool_results": len(evidence["tool_results"]),
        },
        "model_request_receipts": remote_model.receipts,
        "remote_stub_responses": remote_model.stub_responses,
        "producer_trace": trace,
        "independent_evidence": evidence,
        "strict_success": bool(capture["strict_success"] and report.get("strict_success")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the deterministic GHOSTCAP/OpenAI Agents SDK reference workflow.")
    parser.add_argument("--gateway", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    summary = asyncio.run(run_demo(args.gateway))
    print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
    raise SystemExit(0 if summary["strict_success"] else 1)


if __name__ == "__main__":
    main()
