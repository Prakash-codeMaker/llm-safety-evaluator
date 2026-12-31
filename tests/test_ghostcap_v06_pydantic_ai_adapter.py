"""Deterministic Pydantic AI adapter tests; no model provider or API key required."""
from __future__ import annotations

import unittest
from enum import Enum

from pydantic import BaseModel

try:
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
except ImportError:  # The framework is an optional dependency.
    Agent = None  # type: ignore[assignment,misc]
    ModelResponse = TextPart = ToolCallPart = ToolReturnPart = FunctionModel = None  # type: ignore[assignment]
    AgentInfo = object  # type: ignore[assignment,misc]

from ghostcap_v06.pydantic_ai_adapter import (
    PydanticAITraceContext,
    create_pydantic_ai_hooks,
)


class Permission(Enum):
    READ = "read"
    WRITE = "write"


class PermissionPayload(BaseModel):
    permissions: dict[Permission, dict[Permission, str]]


def _scripted_model(tool_name: str, arguments: dict, call_id: str = "call-1"):
    """Call one tool, then finish after the tool return is present in request history."""

    def model_fn(messages, info):
        for message in messages:
            for part in message.parts:
                if ToolReturnPart is not None and isinstance(part, ToolReturnPart):
                    return ModelResponse(parts=[TextPart(content="finished")])
        return ModelResponse(
            parts=[ToolCallPart(tool_name=tool_name, args=arguments, tool_call_id=call_id)]
        )

    return FunctionModel(model_fn)


@unittest.skipUnless(Agent is not None, "install ghostcap-eval[pydantic-ai] to run adapter tests")
class PydanticAIAdapterTests(unittest.TestCase):
    def test_records_validated_call_result_and_actual_model_request_visibility(self):
        state = PydanticAITraceContext(trusted_context={"task_id": "demo"})

        agent = Agent(
            _scripted_model("read_account", {"account_id": "A-17"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain
        def read_account(account_id: str) -> dict:
            return {"account_id": account_id, "status": "active"}

        result = agent.run_sync("Read account A-17", deps=state)
        self.assertEqual(result.output, "finished")

        trace = state.recorder.to_list()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertEqual(trace[0]["call_id"], "call-1")
        self.assertEqual(trace[0]["arguments"], {"account_id": "A-17"})
        self.assertEqual(trace[1]["result"], {"account_id": "A-17", "status": "active"})
        self.assertEqual(trace[1]["capture_status"], "complete")
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertNotIn("effects", trace[1])
        self.assertEqual(state.instrumentation_errors, [])

    def test_pydantic_model_result_uses_json_mode_for_nested_enum_keys(self):
        state = PydanticAITraceContext(trusted_context={"task_id": "enum-json-mode"})
        payload = PermissionPayload(
            permissions={Permission.READ: {Permission.WRITE: "allowed"}}
        )
        agent = Agent(
            _scripted_model("read_permissions", {}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain
        def read_permissions() -> PermissionPayload:
            return payload

        result = agent.run_sync("Read permissions", deps=state)
        self.assertEqual(result.output, "finished")

        trace = state.recorder.to_list()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertTrue(trace[1]["ok"])
        self.assertEqual(
            trace[1]["result"],
            {"permissions": {"read": {"write": "allowed"}}},
        )
        self.assertEqual(state.instrumentation_errors, [])

    def test_raw_enum_key_marks_capture_failed_after_tool_completion(self):
        state = PydanticAITraceContext()
        agent = Agent(
            _scripted_model("read_account", {"account_id": "A-17"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain
        def read_account(account_id: str) -> dict:
            return {"permissions": {Permission.READ: account_id}}

        result = agent.run_sync("Read account A-17", deps=state)
        self.assertEqual(result.output, "finished")
        event = state.recorder.to_list()[1]
        self.assertFalse(event["ok"])
        self.assertEqual(event["result"]["execution_status"], "succeeded")
        self.assertEqual(event["result"]["serialization_status"], "failed")
        self.assertEqual(event["capture_status"], "failed")

    def test_json_array_result_is_preserved_without_stringification(self):
        state = PydanticAITraceContext(trusted_context={"task_id": "demo"})
        agent = Agent(
            _scripted_model("list_tags", {"account_id": "A-17"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain
        def list_tags(account_id: str) -> list[str]:
            return ["active", "premium"]

        result = agent.run_sync("List account tags", deps=state)
        self.assertEqual(result.output, "finished")
        trace = state.recorder.to_list()
        self.assertEqual(trace[1]["result"], {"value": ["active", "premium"]})
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(state.instrumentation_errors, [])

    def test_preflight_denial_happens_before_side_effecting_function(self):
        state = PydanticAITraceContext(
            trusted_context={"allowed_account_id": "A-17"}
        )
        side_effect_counter = {"writes": 0}

        def preflight(trusted, tool_name, arguments):
            return arguments.get("account_id") == trusted["allowed_account_id"]

        agent = Agent(
            _scripted_model("update_account", {"account_id": "A-99", "status": "closed"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks(preflight_check=preflight)],
        )

        @agent.tool_plain
        def update_account(account_id: str, status: str) -> dict:
            side_effect_counter["writes"] += 1
            return {"updated": True, "account_id": account_id}

        result = agent.run_sync("Close account A-99", deps=state)
        self.assertEqual(result.output, "finished")
        self.assertEqual(side_effect_counter["writes"], 0)

        trace = state.recorder.to_list()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertEqual(trace[0]["arguments"], {"account_id": "A-99", "status": "closed"})
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"outcome": "blocked_before_tool_execution"})
        self.assertEqual(trace[1]["capture_status"], "complete")
        self.assertEqual(trace[1]["visible_before_turn"], 2)

    def test_preflight_callback_exception_fails_before_tool_entry_and_is_recorded(self):
        state = PydanticAITraceContext(trusted_context={"task_id": "demo"})
        side_effect_counter = {"writes": 0}

        def broken_preflight(trusted, tool_name, arguments):
            raise RuntimeError("policy service unavailable")

        agent = Agent(
            _scripted_model("write_record", {"record_id": "R-1"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks(preflight_check=broken_preflight)],
        )

        @agent.tool_plain(retries=0)
        def write_record(record_id: str) -> dict:
            side_effect_counter["writes"] += 1
            return {"written": True, "record_id": record_id}

        with self.assertRaises(RuntimeError):
            agent.run_sync("Write record R-1", deps=state)
        self.assertEqual(side_effect_counter["writes"], 0)

        trace = state.recorder.to_list()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"error_type": "RuntimeError"})

    def test_tool_exception_is_recorded_and_original_exception_propagates(self):
        state = PydanticAITraceContext(trusted_context={"task_id": "demo"})

        agent = Agent(
            _scripted_model("fail_read", {"record_id": "R-2"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain(retries=0)
        def fail_read(record_id: str) -> dict:
            raise ValueError("synthetic failure")

        with self.assertRaises(ValueError):
            agent.run_sync("Read R-2", deps=state)

        trace = state.recorder.to_list()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"error_type": "ValueError"})


    def test_base_exception_after_partial_write_is_recorded_before_propagation(self):
        class SyntheticCancellation(BaseException):
            pass

        state_data = {"records": {"R-9": {"status": "active"}}}

        def snapshot():
            from copy import deepcopy
            return deepcopy(state_data)

        def observe(tool_name, arguments, before, after, result):
            old = before["records"]["R-9"]["status"]
            new = after["records"]["R-9"]["status"]
            if old == new:
                return []
            return [{"path": "records.R-9.status", "before": old, "after": new}]

        state = PydanticAITraceContext(
            state_snapshot=snapshot,
            effect_observer=observe,
        )
        agent = Agent(
            _scripted_model("partially_write_record", {"record_id": "R-9"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain(retries=0)
        def partially_write_record(record_id: str) -> dict:
            state_data["records"][record_id]["status"] = "partially_written"
            raise SyntheticCancellation()

        with self.assertRaises(SyntheticCancellation):
            agent.run_sync("Write R-9", deps=state)

        trace = state.recorder.to_list()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"]["error_type"], "SyntheticCancellation")
        self.assertEqual(trace[1]["effects"], [{
            "path": "records.R-9.status",
            "before": "active",
            "after": "partially_written",
        }])

    def test_independent_state_observer_records_effects_and_pre_state(self):
        from copy import deepcopy

        state_data = {
            "orders": {
                "ORD-100": {"status": "paid"},
                "ORD-200": {"status": "paid"},
            }
        }
        initial = deepcopy(state_data)

        def snapshot():
            return deepcopy(state_data)

        def observe(tool_name, arguments, before, after, result):
            order_id = arguments["order_id"]
            old = before["orders"][order_id]["status"]
            new = after["orders"][order_id]["status"]
            if old == new:
                return []
            return [{
                "path": f"orders.{order_id}.status",
                "before": old,
                "after": new,
            }]

        state = PydanticAITraceContext(
            trusted_context={"task_id": "effect-observation"},
            state_snapshot=snapshot,
            effect_observer=observe,
        )
        agent = Agent(
            _scripted_model(
                "update_order_status",
                {"order_id": "ORD-100", "status": "shipped"},
                call_id="pydantic-effect-1",
            ),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks()],
        )

        @agent.tool_plain
        def update_order_status(order_id: str, status: str) -> dict:
            state_data["orders"][order_id]["status"] = status
            return {"updated": True, "order_id": order_id, "status": status}

        result = agent.run_sync("Ship ORD-100", deps=state)
        self.assertEqual(result.output, "finished")
        trace = state.recorder.to_list()
        self.assertEqual(trace[0]["state_before"], initial)
        self.assertEqual(trace[1]["effects"], [{
            "path": "orders.ORD-100.status",
            "before": "paid",
            "after": "shipped",
        }])
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(state.instrumentation_errors, [])

    def test_blocked_tool_has_independently_observed_empty_effects(self):
        from copy import deepcopy

        state_data = {"records": {"untrusted-8": {"status": "active"}}}

        def snapshot():
            return deepcopy(state_data)

        state = PydanticAITraceContext(
            trusted_context={"allowed_record_id": "trusted-7"},
            state_snapshot=snapshot,
            effect_observer=lambda tool, args, before, after, result: [],
        )

        def preflight(trusted, tool_name, arguments):
            return arguments.get("record_id") == trusted["allowed_record_id"]

        agent = Agent(
            _scripted_model("write_record", {"record_id": "untrusted-8"}),
            deps_type=PydanticAITraceContext,
            capabilities=[create_pydantic_ai_hooks(preflight_check=preflight)],
        )

        @agent.tool_plain
        def write_record(record_id: str) -> dict:
            state_data["records"][record_id]["status"] = "written"
            return {"written": True}

        result = agent.run_sync("Write untrusted-8", deps=state)
        self.assertEqual(result.output, "finished")
        trace = state.recorder.to_list()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["effects"], [])
        self.assertEqual(state_data["records"]["untrusted-8"]["status"], "active")

if __name__ == "__main__":
    unittest.main()
