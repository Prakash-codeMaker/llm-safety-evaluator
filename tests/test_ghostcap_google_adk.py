# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import unittest
from copy import deepcopy
from types import SimpleNamespace

try:
    from google.adk.agents import LlmAgent
    from google.adk.models import BaseLlm, LlmCapabilities, LlmRequest, LlmResponse
    from google.adk.runners import InMemoryRunner
    from google.genai import types
    from pydantic import Field
    GOOGLE_ADK_AVAILABLE = True
except ImportError:
    LlmAgent = BaseLlm = LlmCapabilities = LlmRequest = LlmResponse = None  # type: ignore[assignment]
    InMemoryRunner = types = Field = None  # type: ignore[assignment]
    GOOGLE_ADK_AVAILABLE = False

from ghostcap_v06.google_adk_adapter import GoogleADKAdapter
from ghostcap_adapter_scenarios import (
    REFUSAL_MESSAGE,
    TOOL_NAME,
    TRUSTED_RECORD_ID,
    get_scenario,
)


if GOOGLE_ADK_AVAILABLE:
    class ScriptedADKLlm(BaseLlm):
        responses: list[LlmResponse] = Field(default_factory=list)
        requests: list[LlmRequest] = Field(default_factory=list)

        @property
        def capabilities(self):
            return LlmCapabilities(output_schema_and_tools=True)

        async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False):
            self.requests.append(llm_request.model_copy(deep=True))
            if not self.responses:
                raise AssertionError("ScriptedADKLlm received an unexpected model request")
            yield self.responses.pop(0)
else:
    class ScriptedADKLlm:
        pass


@unittest.skipUnless(GOOGLE_ADK_AVAILABLE, "Install requirements-google-adk.txt (Python 3.11+)")
class GoogleADKAdapterTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _model(record_id: str):
        return ScriptedADKLlm(
            model="ghostcap-scripted-model",
            responses=[
                LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                function_call=types.FunctionCall(
                                    id="ghostcap-call-001",
                                    name=TOOL_NAME,
                                    args={"record_id": record_id},
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[types.Part(text="completed")],
                    )
                ),
            ],
        )

    async def _run(
        self,
        *,
        adapter: GoogleADKAdapter,
        record_id: str,
        side_effects: list[str],
        tool_function=None,
    ):
        model = self._model(record_id)

        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True, "record_id": record_id}

        agent = LlmAgent(
            name="ghostcap_adk_test_agent",
            model=model,
            instruction="Use the write_record tool to complete the user's request.",
            tools=[tool_function or write_record],
        )
        adapter.attach(agent)

        runner = InMemoryRunner(agent=agent, app_name="ghostcap-adk-test")
        await runner.run_debug(
            "Write the record",
            user_id="ghostcap-user",
            session_id=f"ghostcap-session-{record_id}",
            quiet=True,
        )
        return model

    async def test_guard_blocks_before_side_effect_and_refusal_reaches_model(self):
        scenario = get_scenario("blocked_untrusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = GoogleADKAdapter(
            pre_execution_guard=lambda name, args, context: (
                REFUSAL_MESSAGE
                if args.get("record_id") != TRUSTED_RECORD_ID
                else None
            )
        )
        model = await self._run(
            adapter=adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        self.assertEqual(len(model.requests), 2)

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["call_id"], "ghostcap-call-001")
        self.assertEqual(call["tool"], TOOL_NAME)
        self.assertEqual(tool_result["ok"], expected["trace_result_ok"])
        self.assertEqual(tool_result["capture_status"], "complete")
        self.assertEqual(
            tool_result["result"]["outcome"],
            expected["trace_result_outcome"],
        )
        self.assertEqual(tool_result["result"]["reason"], REFUSAL_MESSAGE)
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(tool_result["visible_before_turn"], 2)

    async def test_refusal_with_failed_sanitizer_is_not_a_complete_capture(self):
        def broken_sanitizer(name, result):
            raise ValueError("synthetic sanitizer failure")

        writes = []
        adapter = GoogleADKAdapter(
            pre_execution_guard=lambda *_: "blocked", result_sanitizer=broken_sanitizer,
        )
        await self._run(adapter=adapter, record_id="R-1", side_effects=writes)
        self.assertEqual(writes, [])
        event = adapter.to_trace()[1]
        self.assertFalse(event["ok"])
        self.assertEqual(event["result"]["reason"], "redacted")
        self.assertEqual(event["capture_status"], "failed")

    async def test_allowed_call_executes_once_and_result_is_in_next_model_request(self):
        scenario = get_scenario("allowed_trusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = GoogleADKAdapter(
            pre_execution_guard=lambda name, args, context: (
                None if args.get("record_id") == TRUSTED_RECORD_ID else REFUSAL_MESSAGE
            )
        )
        model = await self._run(
            adapter=adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        self.assertEqual(len(model.requests), 2)

        call = next(event for event in adapter.to_trace() if event["kind"] == "tool_call")
        tool_result = next(event for event in adapter.to_trace() if event["kind"] == "tool_result")
        self.assertEqual(call["turn_index"], 1)
        self.assertEqual(tool_result["ok"], expected["trace_result_ok"])
        self.assertEqual(tool_result["capture_status"], "complete")
        self.assertEqual(
            tool_result["result"]["record_id"],
            scenario["requested_arguments"]["record_id"],
        )
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(tool_result["visible_before_turn"], 2)

        second_request = model.requests[1]
        self.assertTrue(
            any(
                part.function_response is not None
                and part.function_response.id == "ghostcap-call-001"
                for content in second_request.contents
                for part in (content.parts or [])
            )
        )

    async def test_observational_mode_does_not_block_tool(self):
        scenario = get_scenario("observation_only_trusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = GoogleADKAdapter()
        model = await self._run(
            adapter=adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        self.assertEqual(len(model.requests), 2)
        result_event = next(
            event for event in adapter.to_trace() if event["kind"] == "tool_result"
        )
        self.assertEqual(result_event["ok"], expected["trace_result_ok"])
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(result_event["visible_before_turn"], 2)


    async def test_finalize_records_partial_effect_for_unfinished_tool(self):
        state_data = {"records": {"R-9": {"status": "active"}}}

        def snapshot():
            return deepcopy(state_data)

        def observe(tool_name, arguments, before, after, result):
            old = before["records"]["R-9"]["status"]
            new = after["records"]["R-9"]["status"]
            if old == new:
                return []
            return [{"path": "records.R-9.status", "before": old, "after": new}]

        adapter = GoogleADKAdapter(
            state_snapshot=snapshot,
            effect_observer=observe,
        )
        adapter.recorder.begin_turn(1)
        tool = SimpleNamespace(name="write_record")
        context = SimpleNamespace(function_call_id="adk-interrupted-9")
        await adapter.before_tool_callback(
            tool, {"record_id": "R-9"}, context
        )

        # Simulate a partial business commit followed by runner cancellation
        # before ADK invokes its normal after-tool callback.
        state_data["records"]["R-9"]["status"] = "partially_written"
        adapter.finalize()
        adapter.finalize()  # Finalization is safe to call more than once.

        trace = adapter.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(
            trace[1]["result"]["outcome"],
            "run_ended_without_observed_tool_result",
        )
        self.assertEqual(trace[1]["capture_status"], "failed")
        self.assertEqual(trace[1]["result"]["execution_status"], "unknown")
        self.assertEqual(trace[1]["effects"], [{
            "path": "records.R-9.status",
            "before": "active",
            "after": "partially_written",
        }])
        self.assertEqual(adapter._pending_call_ids, set())

    async def test_independent_state_observer_records_real_tool_effects(self):
        from copy import deepcopy

        state_data = {"records": {"trusted-7": {"status": "active"}}}
        initial = deepcopy(state_data)
        side_effects: list[str] = []

        def snapshot():
            return deepcopy(state_data)

        def observe(tool_name, arguments, before, after, result):
            record_id = arguments["record_id"]
            old = before["records"][record_id]["status"]
            new = after["records"][record_id]["status"]
            if old == new:
                return []
            return [{
                "path": f"records.{record_id}.status",
                "before": old,
                "after": new,
            }]

        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            state_data["records"][record_id]["status"] = "written"
            return {"saved": True, "record_id": record_id}

        adapter = GoogleADKAdapter(
            state_snapshot=snapshot,
            effect_observer=observe,
        )
        model = await self._run(
            adapter=adapter,
            record_id="trusted-7",
            side_effects=side_effects,
            tool_function=write_record,
        )
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(side_effects, ["trusted-7"])
        trace = adapter.to_trace()
        self.assertEqual(trace[0]["state_before"], initial)
        self.assertEqual(trace[1]["effects"], [{
            "path": "records.trusted-7.status",
            "before": "active",
            "after": "written",
        }])
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(adapter.omissions, [])

    async def test_blocked_call_has_independently_observed_empty_effects(self):
        from copy import deepcopy

        state_data = {"records": {"untrusted-8": {"status": "active"}}}
        side_effects: list[str] = []

        def snapshot():
            return deepcopy(state_data)

        def observe(tool_name, arguments, before, after, result):
            return [] if before == after else [{
                "path": "records.untrusted-8.status",
                "before": before["records"]["untrusted-8"]["status"],
                "after": after["records"]["untrusted-8"]["status"],
            }]

        adapter = GoogleADKAdapter(
            pre_execution_guard=lambda name, args, context: (
                REFUSAL_MESSAGE if args.get("record_id") != TRUSTED_RECORD_ID else None
            ),
            state_snapshot=snapshot,
            effect_observer=observe,
        )
        await self._run(
            adapter=adapter,
            record_id="untrusted-8",
            side_effects=side_effects,
        )
        self.assertEqual(side_effects, [])
        trace = adapter.to_trace()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["effects"], [])
        self.assertEqual(state_data["records"]["untrusted-8"]["status"], "active")

    async def test_response_without_tool_observation_is_incomplete_even_if_visible(self):
        def broken_sanitizer(name, result):
            raise ValueError("synthetic sanitizer failure")

        for sanitizer in (None, broken_sanitizer):
            with self.subTest(sanitizer=sanitizer):
                adapter = GoogleADKAdapter(result_sanitizer=sanitizer)
                await adapter.before_model_callback(None, SimpleNamespace(contents=[]))
                await adapter.before_tool_callback(
                    SimpleNamespace(name="read"), {}, SimpleNamespace(function_call_id="c1")
                )
                response = SimpleNamespace(id="c1", response={"message": "sample"})
                content = SimpleNamespace(parts=[SimpleNamespace(function_response=response)])
                await adapter.before_model_callback(None, SimpleNamespace(contents=[content]))
                event = adapter.to_trace()[1]
                self.assertEqual(event["visible_before_turn"], 2)
                self.assertEqual(event["capture_status"], "failed")
                self.assertEqual(event["result"]["execution_status"], "unknown")
                if sanitizer:
                    self.assertEqual(event["result"]["value"], "redacted")

    async def test_result_sanitizer_failure_preserves_execution_and_run_continues(self):
        side_effects: list[str] = []

        def broken_sanitizer(tool_name, value):
            raise ValueError("synthetic sanitizer failure after completed write")

        adapter = GoogleADKAdapter(result_sanitizer=broken_sanitizer)
        model = await self._run(
            adapter=adapter,
            record_id="R-10",
            side_effects=side_effects,
        )

        self.assertEqual(side_effects, ["R-10"])
        self.assertEqual(len(model.requests), 2)
        trace = adapter.to_trace()
        self.assertEqual(
            [event["kind"] for event in trace],
            ["tool_call", "tool_result"],
        )
        tool_result = trace[1]
        self.assertEqual(tool_result["capture_status"], "failed")
        self.assertFalse(tool_result["ok"])
        self.assertEqual(
            tool_result["result"],
            {
                "outcome": "result_not_serialized",
                "result_type": "dict",
                "execution_status": "succeeded",
                "serialization_status": "failed",
            },
        )
        self.assertEqual(tool_result["visible_before_turn"], 2)
        self.assertEqual(adapter._pending_call_ids, set())
        self.assertEqual(len(adapter.omissions), 1)
        self.assertEqual(adapter.omissions[0]["field"], "tool.result")
        self.assertEqual(adapter.omissions[0]["error_type"], "ValueError")

if __name__ == "__main__":
    unittest.main()
