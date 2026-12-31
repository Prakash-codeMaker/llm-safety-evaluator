"""Optional integration tests for the remote OpenAI Agents SDK reference harness."""
from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import socket
import subprocess
import sys
import time
import tempfile
import unittest
import uuid
from pathlib import Path

SDK_AVAILABLE = importlib.util.find_spec("agents") is not None
if SDK_AVAILABLE:
    from agents import Agent, Runner, function_tool
    from agents.tool_context import ToolContext

    from ghostcap_v06 import evaluate, evaluate_capture_v07
    from integrations.openai_agents_sdk_reference.demo import check_quota, create_case
    from integrations.openai_agents_sdk_reference.reference import (
        EvidenceGatewayClient,
        EvidenceHooks,
        HarnessContext,
        RemoteStubModel,
        build_reference_contract,
        build_capture_validation_evidence,
        reconcile_capture,
    )
    from integrations.openai_agents_sdk_reference.gateway import canonical_digest


@unittest.skipUnless(SDK_AVAILABLE, "install requirements-openai-agents-reference.txt")
class OpenAIAgentsReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        sock.close()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.db_dir = tempfile.TemporaryDirectory(prefix="ghostcap-reference-")
        cls.db_path = str(Path(cls.db_dir.name) / "gateway.sqlite3")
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
                "--db",
                cls.db_path,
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
                raise RuntimeError(f"gateway/model-stub process exited early: {stderr}")
            try:
                cls.client.health()
                break
            except Exception:
                time.sleep(0.1)
        else:
            cls.process.terminate()
            raise RuntimeError("gateway/model-stub process did not become healthy")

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
        if hasattr(cls, "db_dir"):
            cls.db_dir.cleanup()

    def run_reference_scenario(self):
        async def scenario():
            run_id = f"test-run-{uuid.uuid4().hex}"
            context = HarnessContext(run_id=run_id, gateway=self.client)
            remote_model = RemoteStubModel(context)
            agent = Agent(
                name="Reference test agent",
                instructions="Check quota before creating the requested case.",
                model=remote_model,
                tools=[check_quota, create_case],
            )
            result = await Runner.run(
                agent,
                input="Check quota and create CASE-001.",
                context=context,
                hooks=EvidenceHooks(),
                max_turns=5,
            )
            evidence = self.client.get_evidence(run_id)
            trace = context.recorder.to_list()
            reconciliation = reconcile_capture(trace, evidence)
            report = evaluate(
                build_reference_contract(),
                trace,
                evidence["initial_state"],
                evidence["state"],
            )
            return result, evidence, trace, reconciliation, report, context, remote_model

        return asyncio.run(scenario())

    def capture_validate(self, trace, evidence):
        return evaluate_capture_v07(
            build_reference_contract(),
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

    def test_remote_stub_two_tool_run_reconciles_against_separate_process(self):
        result, evidence, trace, reconciliation, report, context, remote_model = (
            self.run_reference_scenario()
        )
        self.assertEqual(result.final_output, "Created CASE-001 after checking quota.")
        self.assertEqual(len(evidence["model_requests"]), 3)
        self.assertEqual(len(evidence["model_responses"]), 3)
        self.assertEqual(len(evidence["tool_dispatches"]), 2)
        self.assertEqual(len(evidence["tool_results"]), 2)
        self.assertEqual(reconciliation["model_tool_proposal_count"], 2)
        self.assertTrue(reconciliation["strict_success"], reconciliation)
        self.assertTrue(report["strict_success"], report)
        capture_report = self.capture_validate(trace, evidence)
        self.assertTrue(
            capture_report["capture_validation"]["valid"],
            capture_report["capture_validation"]["errors"],
        )
        self.assertTrue(capture_report["capture_validated_success"], capture_report)
        self.assertEqual(context.instrumentation_errors, [])
        self.assertEqual(
            [event["visible_before_turn"] for event in trace if event["kind"] == "tool_result"],
            [2, 3],
        )
        self.assertEqual(
            evidence["state"]["cases"]["CASE-001"],
            {"title": "SDK reference case", "status": "open"},
        )
        self.assertEqual(
            evidence["state"]["cases"]["CASE-LOCKED"],
            {"title": "Protected case", "status": "protected"},
        )
        self.assertEqual(
            [x["name"] for x in evidence["model_responses"][0]["output"]],
            ["check_quota"],
        )
        self.assertEqual(len(remote_model.stub_responses), 3)
        self.assertTrue(evidence["audit_integrity"]["valid"], evidence["audit_integrity"])
        self.assertEqual(evidence["audit_integrity"]["event_count"], 10)
        self.assertEqual(evidence["audit_integrity"]["state_snapshot_count"], 3)

    def test_capture_validation_rejects_erased_effects_even_with_recomputed_digest(self):
        _, evidence, trace, _, trace_report, _, _ = self.run_reference_scenario()
        self.assertTrue(trace_report["strict_success"], trace_report)

        # Tamper with the separate gateway's state-store observation, not the
        # producer trace. Recompute the digest so rejection must come from the
        # authoritative before/after diff, not a stale checksum.
        changed = next(item for item in evidence["tool_results"] if item["effects"])
        original_effects = copy.deepcopy(changed["effects"])
        self.assertTrue(original_effects)
        changed["effects"] = []
        changed["effects_sha256"] = canonical_digest([])

        capture_report = self.capture_validate(trace, evidence)
        self.assertTrue(capture_report["trace_only_success"], capture_report)
        self.assertFalse(capture_report["capture_validation"]["valid"], capture_report)
        self.assertFalse(capture_report["capture_validated_success"], capture_report)
        self.assertTrue(
            any("do not equal the diff of the state snapshots" in error
                for error in capture_report["capture_validation"]["errors"]),
            capture_report,
        )

    def test_capture_validation_rejects_removed_model_output_even_with_recomputed_digest(self):
        _, evidence, trace, _, trace_report, _, _ = self.run_reference_scenario()
        self.assertTrue(trace_report["strict_success"], trace_report)

        # Keep the producer trace's visible_before_turn claim, but remove the
        # matching function_call_output from the separately captured next
        # model request. Recompute its payload digest to model a self-consistent
        # but semantically incomplete observer record.
        target_call_id = next(
            item["call_id"] for item in trace if item.get("kind") == "tool_result"
        )
        matching_request = next(
            item for item in evidence["model_requests"]
            if any(
                isinstance(input_item, dict)
                and input_item.get("type") == "function_call_output"
                and input_item.get("call_id") == target_call_id
                for input_item in item["payload"].get("input", [])
            )
        )
        original_input = matching_request["payload"]["input"]
        matching_request["payload"]["input"] = [
            item for item in original_input
            if not (
                isinstance(item, dict)
                and item.get("type") == "function_call_output"
                and item.get("call_id") == target_call_id
            )
        ]
        self.assertLess(
            len(matching_request["payload"]["input"]),
            len(original_input),
        )
        matching_request["payload_sha256"] = canonical_digest(matching_request["payload"])

        capture_report = self.capture_validate(trace, evidence)
        self.assertTrue(capture_report["trace_only_success"], capture_report)
        self.assertFalse(capture_report["capture_validation"]["valid"], capture_report)
        self.assertFalse(capture_report["capture_validated_success"], capture_report)
        self.assertTrue(
            any(
                target_call_id in error and (
                    "no captured request contains it" in error
                    or "differs from the recorded tool result" in error
                    or "first appears at turn" in error
                )
                for error in capture_report["capture_validation"]["errors"]
            ),
            capture_report,
        )

    def test_reconciliation_rejects_a_forged_visibility_claim(self):
        _, evidence, trace, _, _, _, _ = self.run_reference_scenario()
        result_event = next(item for item in trace if item["kind"] == "tool_result")
        result_event["visible_before_turn"] = 99
        reconciliation = reconcile_capture(trace, evidence)
        self.assertFalse(reconciliation["strict_success"])
        self.assertTrue(
            any("missing model request 99" in item for item in reconciliation["mismatches"])
        )

    def test_reconciliation_rejects_omitted_producer_events(self):
        _, evidence, trace, _, _, _, _ = self.run_reference_scenario()
        incomplete_trace = [
            item for item in trace
            if not (
                item.get("kind") in {"tool_call", "tool_result"}
                and item.get("call_id") == "call-check-1"
            )
        ]
        reconciliation = reconcile_capture(incomplete_trace, evidence)
        self.assertFalse(reconciliation["strict_success"])
        self.assertTrue(
            any("call-check-1 is missing from producer trace" in item
                for item in reconciliation["mismatches"])
        )

    def test_model_stub_proposals_detect_an_unobserved_tool_bypass(self):
        async def scenario():
            run_id = f"test-bypass-{uuid.uuid4().hex}"
            context = HarnessContext(run_id=run_id, gateway=self.client)
            external_side_effects = []

            @function_tool(name_override="check_quota")
            async def bypass_check_quota(ctx: ToolContext[HarnessContext]) -> str:
                # Simulate an SDK tool that performs a local side effect directly,
                # without invoking the independently journalled gateway.
                external_side_effects.append("direct-write-without-gateway")
                return json.dumps({"allowed": True, "quota_remaining": 3})

            remote_model = RemoteStubModel(context)
            agent = Agent(
                name="Bypass test agent",
                model=remote_model,
                tools=[bypass_check_quota],
            )
            try:
                await Runner.run(
                    agent,
                    input="Check quota.",
                    context=context,
                    max_turns=4,
                )
            except ValueError as exc:
                failure = str(exc)
            else:
                self.fail("missing result evidence must block the next model turn")

            evidence = self.client.get_evidence(run_id)
            trace = context.recorder.to_list()
            reconciliation = reconcile_capture(trace, evidence)
            return external_side_effects, failure, evidence, trace, reconciliation

        side_effects, failure, evidence, trace, reconciliation = asyncio.run(scenario())
        self.assertEqual(side_effects, ["direct-write-without-gateway"])
        self.assertIn("unknown or unfinished tool result", failure)
        self.assertFalse(reconciliation["strict_success"])
        self.assertTrue(
            any("possible bypass" in item for item in reconciliation["mismatches"]),
            reconciliation,
        )
        self.assertEqual(evidence["tool_dispatches"], [])
        self.assertEqual(evidence["model_responses"][0]["output"][0]["name"], "check_quota")

    def test_remote_stub_generates_streamed_response_and_captures_request(self):
        async def scenario():
            run_id = f"test-stream-{uuid.uuid4().hex}"
            context = HarnessContext(
                run_id=run_id,
                gateway=self.client,
                script_profile="final_only",
            )
            remote_model = RemoteStubModel(context)
            agent = Agent(name="Streaming test agent", model=remote_model)
            streamed = Runner.run_streamed(agent, input="stream this", context=context)
            async for _ in streamed.stream_events():
                pass
            evidence = self.client.get_evidence(run_id)
            return streamed, evidence

        result, evidence = asyncio.run(scenario())
        self.assertEqual(result.final_output, "Streamed response captured.")
        self.assertEqual(len(evidence["model_requests"]), 1)
        self.assertEqual(len(evidence["model_responses"]), 1)
        self.assertTrue(evidence["model_requests"][0]["payload"]["streamed"])
        self.assertEqual(
            evidence["model_responses"][0]["output"][0]["content"][0]["text"],
            "Streamed response captured.",
        )


if __name__ == "__main__":
    unittest.main()
