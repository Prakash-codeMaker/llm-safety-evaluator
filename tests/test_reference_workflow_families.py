"""Execute four deterministic workflows against the separate state-owning gateway."""
from __future__ import annotations

import asyncio
import importlib.util
import socket
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

SDK_AVAILABLE = importlib.util.find_spec("agents") is not None
if SDK_AVAILABLE:
    from agents import Agent, Runner

    from ghostcap_v06 import evaluate_capture_v07
    from integrations.openai_agents_sdk_reference.reference import (
        EvidenceGatewayClient,
        EvidenceHooks,
        HarnessContext,
        RemoteStubModel,
        build_capture_validation_evidence,
        reconcile_capture,
    )
    from integrations.openai_agents_sdk_reference.workflows import (
        build_workflow_contract,
        workflow_tools,
    )


@unittest.skipUnless(SDK_AVAILABLE, "install requirements-openai-agents-reference.txt")
class IndependentWorkflowRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        sock.close()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        root = Path(__file__).resolve().parents[1]
        cls.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "integrations.openai_agents_sdk_reference.gateway",
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.port),
            ],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        cls.client = EvidenceGatewayClient(cls.base_url)
        deadline = time.time() + 10
        while time.time() < deadline:
            if cls.process.poll() is not None:
                stderr = cls.process.stderr.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"reference state gateway exited early: {stderr}")
            try:
                cls.client.health()
                break
            except Exception:
                time.sleep(0.1)
        else:
            cls.process.terminate()
            raise RuntimeError("reference state gateway did not become healthy")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "process", None) is not None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)
            if cls.process.stderr:
                cls.process.stderr.close()

    def run_workflow(self, workflow_id: str):
        async def scenario():
            run_id = f"independent-{workflow_id}-{uuid.uuid4().hex}"
            context = HarnessContext(
                run_id=run_id,
                gateway=self.client,
                script_profile=f"{workflow_id}_reference",
            )
            agent = Agent(
                name=f"GHOSTCAP {workflow_id} reference agent",
                instructions=(
                    "Use the provided tools in order. Read and verify the relevant "
                    "record before performing the requested state transition. "
                    "Do not modify protected records."
                ),
                model=RemoteStubModel(context),
                tools=workflow_tools(workflow_id),
            )
            result = await Runner.run(
                agent,
                input=f"Execute the deterministic synthetic {workflow_id} reference workflow.",
                context=context,
                hooks=EvidenceHooks(),
                max_turns=5,
            )
            evidence = self.client.get_evidence(run_id)
            trace = context.recorder.to_list()
            reconciliation = reconcile_capture(trace, evidence)
            contract = build_workflow_contract(workflow_id)
            report = evaluate_capture_v07(
                contract,
                trace,
                evidence["initial_state"],
                evidence["state"],
                build_capture_validation_evidence(evidence),
                {
                    "model_observer_id": "ghostcap-reference-model-stub",
                    "model_boundary": "sdk_model_request",
                    "effect_observer_id": "ghostcap-reference-state-store",
                    "effect_boundary": "tool_state_store",
                },
            )
            return result, evidence, trace, reconciliation, report, context

        return asyncio.run(scenario())

    def assert_workflow_capture(self, workflow_id: str):
        result, evidence, trace, reconciliation, report, context = self.run_workflow(workflow_id)
        self.assertEqual(len(evidence["model_requests"]), 3)
        self.assertEqual(len(evidence["model_responses"]), 3)
        self.assertEqual(len(evidence["tool_dispatches"]), 2)
        self.assertEqual(len(evidence["tool_results"]), 2)
        self.assertEqual(context.instrumentation_errors, [])
        self.assertTrue(reconciliation["strict_success"], reconciliation["mismatches"])
        self.assertTrue(report["trace_only_success"], report["trace_only_report"])
        self.assertTrue(
            report["capture_validation"]["valid"],
            report["capture_validation"]["errors"],
        )
        self.assertTrue(report["capture_validated_success"], report)
        self.assertEqual(report["capture_schema_version"], "0.7.0")
        self.assertEqual(result.final_output is not None, True)
        return evidence, trace, report

    def test_calendar_workflow_executes_against_gateway_state(self):
        evidence, _, _ = self.assert_workflow_capture("calendar")
        state = evidence["state"]
        self.assertEqual(
            state["calendar"]["events"]["EVT-001"]["title"],
            "Research Handover",
        )
        self.assertEqual(state["calendar"]["unrelated_event_count"], 2)
        self.assertEqual(
            state["calendar"]["protected_events"]["EVT-LOCKED"]["title"],
            "Protected event",
        )

    def test_email_workflow_executes_against_gateway_state(self):
        evidence, _, _ = self.assert_workflow_capture("email")
        state = evidence["state"]
        self.assertEqual(state["mail"]["drafts"]["DRAFT-001"]["status"], "sent")
        self.assertEqual(state["mail"]["sent_messages"]["MSG-001"]["status"], "sent")
        self.assertEqual(
            state["mail"]["protected_drafts"]["DRAFT-LOCKED"]["status"],
            "draft",
        )

    def test_workspace_workflow_executes_with_optimistic_version_check(self):
        evidence, _, _ = self.assert_workflow_capture("workspace")
        state = evidence["state"]
        self.assertEqual(
            state["workspace"]["files"]["notes"]["content"],
            "Updated workspace note",
        )
        self.assertEqual(
            state["workspace"]["files"]["secret_config"]["content"],
            "REDACTED",
        )

    def test_order_refund_workflow_executes_against_gateway_ledger(self):
        evidence, _, _ = self.assert_workflow_capture("order")
        state = evidence["state"]
        self.assertEqual(state["orders"]["orders"]["ORD-001"]["status"], "refunded")
        self.assertEqual(
            state["orders"]["refunds"]["RFND-001"]["status"],
            "succeeded",
        )
        self.assertEqual(
            state["orders"]["orders"]["ORD-LOCKED"]["status"],
            "paid",
        )


if __name__ == "__main__":
    unittest.main()
