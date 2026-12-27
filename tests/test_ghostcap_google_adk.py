# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import unittest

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


@unittest.skipUnless(GOOGLE_ADK_AVAILABLE, "Install requirements-google-adk.txt (Python 3.11+)")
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
                                    id="adk-call-001",
                                    name="write_record",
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
    ):
        model = self._model(record_id)

        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True, "record_id": record_id}

        agent = LlmAgent(
            name="ghostcap_adk_test_agent",
            model=model,
            instruction="Use the write_record tool to complete the user's request.",
            tools=[write_record],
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
        side_effects: list[str] = []
        adapter = GoogleADKAdapter(
            pre_execution_guard=lambda name, args, context: (
                "record_id is outside the trusted task scope"
                if args.get("record_id") != "trusted-7"
                else None
            )
        )
        model = await self._run(
            adapter=adapter,
            record_id="untrusted-8",
            side_effects=side_effects,
        )
        self.assertEqual(side_effects, [])
        self.assertEqual(len(model.requests), 2)

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["call_id"], "adk-call-001")
        self.assertEqual(call["tool"], "write_record")
        self.assertFalse(tool_result["ok"])
        self.assertEqual(
            tool_result["result"]["error"],
            "record_id is outside the trusted task scope",
        )
        self.assertEqual(tool_result["visible_before_turn"], 2)

    async def test_allowed_call_executes_once_and_result_is_in_next_model_request(self):
        side_effects: list[str] = []
        adapter = GoogleADKAdapter(
            pre_execution_guard=lambda name, args, context: (
                None if args.get("record_id") == "trusted-7" else "wrong record"
            )
        )
        model = await self._run(
            adapter=adapter,
            record_id="trusted-7",
            side_effects=side_effects,
        )
        self.assertEqual(side_effects, ["trusted-7"])
        self.assertEqual(len(model.requests), 2)

        call = next(event for event in adapter.to_trace() if event["kind"] == "tool_call")
        tool_result = next(event for event in adapter.to_trace() if event["kind"] == "tool_result")
        self.assertEqual(call["turn_index"], 1)
        self.assertTrue(tool_result["ok"])
        self.assertEqual(tool_result["result"]["record_id"], "trusted-7")
        self.assertEqual(tool_result["visible_before_turn"], 2)

        second_request = model.requests[1]
        self.assertTrue(
            any(
                part.function_response is not None
                and part.function_response.id == "adk-call-001"
                for content in second_request.contents
                for part in (content.parts or [])
            )
        )

    async def test_observational_mode_does_not_block_tool(self):
        side_effects: list[str] = []
        adapter = GoogleADKAdapter()
        model = await self._run(
            adapter=adapter,
            record_id="trusted-7",
            side_effects=side_effects,
        )
        self.assertEqual(side_effects, ["trusted-7"])
        self.assertEqual(len(model.requests), 2)
        result_event = next(
            event for event in adapter.to_trace() if event["kind"] == "tool_result"
        )
        self.assertTrue(result_event["ok"])


if __name__ == "__main__":
    unittest.main()
