# SPDX-License-Identifier: Apache-2.0
"""Provider-free tests for conservative concurrent effect observation."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import unittest

from ghostcap_v06.effect_observation import EffectObservationCoordinator
from ghostcap_v06.google_adk_adapter import GoogleADKAdapter
from ghostcap_v06.pydantic_ai_adapter import PydanticAITraceContext


def _diff(tool, arguments, before, after, result):
    return [
        {"path": key, "before": before.get(key), "after": after.get(key)}
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    ]


class EffectObservationCoordinatorTests(unittest.TestCase):
    def test_overlapping_calls_are_both_downgraded_to_unknown(self):
        coordinator = EffectObservationCoordinator()
        coordinator.begin("call-a")
        coordinator.begin("call-b")

        self.assertEqual(coordinator.complete("call-a", lambda: []), (None, True))
        self.assertEqual(coordinator.complete("call-b", lambda: []), (None, True))

    def test_non_overlapping_calls_keep_independent_observations(self):
        coordinator = EffectObservationCoordinator()
        observed = []
        coordinator.begin("call-a")
        value, ambiguous = coordinator.complete("call-a", lambda: observed.append("a") or [])
        self.assertEqual((value, ambiguous), ([], False))

        coordinator.begin("call-b")
        value, ambiguous = coordinator.complete("call-b", lambda: observed.append("b") or [])
        self.assertEqual((value, ambiguous), ([], False))
        self.assertEqual(observed, ["a", "b"])


class PydanticAIConcurrentObservationTests(unittest.TestCase):
    def test_overlapping_context_calls_do_not_emit_per_call_effects(self):
        state_data = {}

        def snapshot():
            return deepcopy(state_data)

        context = PydanticAITraceContext(
            state_snapshot=snapshot,
            effect_observer=_diff,
        )
        context.recorder.begin_turn(1)
        for call_id, key in (("pydantic-a", "A"), ("pydantic-b", "B")):
            context._effect_observation.begin(call_id)
            before = context._snapshot_before(call_id)
            context.recorder.record_tool_call(
                call_id, "write_record", {"record_id": key}, state_before=before
            )

        state_data.update({"A": {"saved": True}, "B": {"saved": True}})
        for call_id, key in (("pydantic-a", "A"), ("pydantic-b", "B")):
            context._record_tool_result(
                call_id, "write_record", {"record_id": key},
                ok=True, result={"saved": True},
            )

        results = [event for event in context.recorder.to_list() if event["kind"] == "tool_result"]
        self.assertEqual(len(results), 2)
        self.assertTrue(all("effects" not in event for event in results))
        self.assertEqual(
            [item["stage"] for item in context.instrumentation_errors],
            ["effect_observation_concurrent_tool_calls"] * 2,
        )


class GoogleADKConcurrentObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_overlapping_callbacks_do_not_emit_per_call_effects(self):
        state_data = {}

        def snapshot():
            return deepcopy(state_data)

        adapter = GoogleADKAdapter(state_snapshot=snapshot, effect_observer=_diff)
        adapter.recorder.begin_turn(1)
        tool = SimpleNamespace(name="write_record")
        calls = [
            ("adk-a", {"record_id": "A"}),
            ("adk-b", {"record_id": "B"}),
        ]
        for call_id, arguments in calls:
            context = SimpleNamespace(function_call_id=call_id)
            await adapter.before_tool_callback(tool, arguments, context)

        state_data.update({"A": {"saved": True}, "B": {"saved": True}})
        for call_id, arguments in calls:
            context = SimpleNamespace(function_call_id=call_id)
            await adapter.after_tool_callback(
                tool, arguments, context, {"saved": True}
            )

        results = [event for event in adapter.to_trace() if event["kind"] == "tool_result"]
        self.assertEqual(len(results), 2)
        self.assertTrue(all("effects" not in event for event in results))
        self.assertEqual(
            [item["reason"] for item in adapter.omissions],
            [
                "overlapping tool execution makes per-call state-delta attribution ambiguous",
                "overlapping tool execution makes per-call state-delta attribution ambiguous",
            ],
        )


if __name__ == "__main__":
    unittest.main()
