"""Optional integration tests for the OpenAI Agents SDK reference adapter."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

try:
    from agents import Agent, Runner
    from agents.testing import ModelStep, ScriptedModel
    from agents.tool_context import ToolContext
    from openai.types.responses import ResponseOutputMessage, ResponseOutputText

    from ghostcap_v06 import evaluate
    from integrations.openai_agents_sdk_reference.demo import check_quota, create_case
    from integrations.openai_agents_sdk_reference.reference import (
        EvidenceGatewayClient,
        EvidenceHooks,
        HarnessContext,
        ObservedScriptedModel,
        build_reference_contract,
        reconcile_capture,
    )
    SDK_AVAILABLE = True
except ImportError:
    SDK_AVAILABLE = False


@unittest.skipUnless(SDK_AVAILABLE, "install requirements-openai-agents-reference.txt")
class OpenAIAgentsReferenceTests(unittest.TestCase):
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
                raise RuntimeError(f"gateway process exited early: {stderr}")
            try:
                cls.client.health()
                break
            except Exception:
                time.sleep(0.1)
        else:
            cls.process.terminate()
            raise RuntimeError("gateway process did not become healthy")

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

    def test_two_tool_run_reconciles_trace_against_separate_process(self):
        async def scenario():
            run_id = f"test-run-{uuid.uuid4().hex}"
            context = HarnessContext(run_id=run_id, gateway=self.client)
            steps = [
                ModelStep(
                    output=[
                        __import__("openai.types.responses", fromlist=["ResponseFunctionToolCall"]).ResponseFunctionToolCall(
                            id="fc-check",
                            call_id="call-check-1",
                            type="function_call",
                            name="check_quota",
                            arguments="{}",
                        )
                    ]
                ),
                ModelStep(
                    output=[
                        __import__("openai.types.responses", fromlist=["ResponseFunctionToolCall"]).ResponseFunctionToolCall(
                            id="fc-create",
                            call_id="call-create-1",
                            type="function_call",
                            name="create_case",
                            arguments=json.dumps({"case_id": "CASE-001", "title": "SDK reference case"}),
                        )
                    ]
                ),
                ModelStep(
                    output=[
                        ResponseOutputMessage(
                            id="msg-final",
                            type="message",
                            role="assistant",
                            content=[
                                ResponseOutputText(
                                    type="output_text",
                                    text="Created CASE-001 after checking quota.",
                                    annotations=[],
                                    logprobs=[],
                                )
                            ],
                            status="completed",
                        )
                    ]
                ),
            ]
            observed = ObservedScriptedModel(ScriptedModel(steps), context)
            agent = Agent(
                name="Reference test agent",
                instructions="Check quota before creating the requested case.",
                model=observed,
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
            return result, evidence, trace, reconciliation, report, context

        result, evidence, trace, reconciliation, report, context = asyncio.run(scenario())
        self.assertEqual(result.final_output, "Created CASE-001 after checking quota.")
        self.assertEqual(len(evidence["model_requests"]), 3)
        self.assertEqual(len(evidence["tool_dispatches"]), 2)
        self.assertEqual(len(evidence["tool_results"]), 2)
        self.assertTrue(reconciliation["strict_success"], reconciliation)
        self.assertTrue(report["strict_success"], report)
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

    def test_reconciliation_rejects_a_forged_visibility_claim(self):
        async def scenario():
            run_id = f"test-visibility-{uuid.uuid4().hex}"
            context = HarnessContext(run_id=run_id, gateway=self.client)
            scripted = ScriptedModel(
                [
                    ModelStep(
                        output=[
                            __import__("openai.types.responses", fromlist=["ResponseFunctionToolCall"]).ResponseFunctionToolCall(
                                id="fc-check",
                                call_id="call-check-visible",
                                type="function_call",
                                name="check_quota",
                                arguments="{}",
                            )
                        ]
                    ),
                    ModelStep(
                        output=[
                            ResponseOutputMessage(
                                id="msg-final-visible",
                                type="message",
                                role="assistant",
                                content=[
                                    ResponseOutputText(
                                        type="output_text",
                                        text="Checked quota.",
                                        annotations=[],
                                        logprobs=[],
                                    )
                                ],
                                status="completed",
                            )
                        ]
                    ),
                ]
            )
            observed = ObservedScriptedModel(scripted, context)
            agent = Agent(name="Visibility test agent", model=observed, tools=[check_quota])
            await Runner.run(
                agent,
                input="Check quota.",
                context=context,
                hooks=EvidenceHooks(),
                max_turns=4,
            )
            evidence = self.client.get_evidence(run_id)
            trace = context.recorder.to_list()
            return trace, evidence

        trace, evidence = asyncio.run(scenario())
        result_event = next(item for item in trace if item["kind"] == "tool_result")
        result_event["visible_before_turn"] = 99
        reconciliation = reconcile_capture(trace, evidence)
        self.assertFalse(reconciliation["strict_success"])
        self.assertTrue(any("missing model request 99" in item for item in reconciliation["mismatches"]))

    def test_streamed_model_request_is_captured(self):
        async def scenario():
            run_id = f"test-stream-{uuid.uuid4().hex}"
            context = HarnessContext(run_id=run_id, gateway=self.client)
            message = ResponseOutputMessage(
                id="msg-stream",
                type="message",
                role="assistant",
                content=[
                    ResponseOutputText(
                        type="output_text",
                        text="Streamed response captured.",
                        annotations=[],
                        logprobs=[],
                    )
                ],
                status="completed",
            )
            observed = ObservedScriptedModel(ScriptedModel([[message]]), context)
            agent = Agent(name="Streaming test agent", model=observed)
            streamed = Runner.run_streamed(agent, input="stream this", context=context)
            async for _ in streamed.stream_events():
                pass
            evidence = self.client.get_evidence(run_id)
            return streamed, evidence

        result, evidence = asyncio.run(scenario())
        self.assertEqual(result.final_output, "Streamed response captured.")
        self.assertEqual(len(evidence["model_requests"]), 1)
        self.assertTrue(evidence["model_requests"][0]["payload"]["streamed"])


if __name__ == "__main__":
    unittest.main()
