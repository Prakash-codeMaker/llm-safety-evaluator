"""End-to-end tests for the observer-backed OpenAI Agents tool boundary."""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

try:
    from agents import Agent, function_tool
    from agents.tool import FunctionTool
except ImportError:
    Agent = None
    function_tool = None
    FunctionTool = None

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.observer_gateway import LocalPythonToolGateway, ObserverJournal, verify_observer_stream
from ghostcap_v06.observer_gateway_http import (
    ObserverGatewayController,
    RemotePythonToolGateway,
    create_observer_gateway_server,
)
from ghostcap_v06.observer_agents import (
    ObserverBackedOpenAIAgentsHooks,
    ObserverRuntimeConfigurationError,
    wrap_openai_agents_agent,
)


def keypair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


@unittest.skipUnless(Agent is not None, "OpenAI Agents SDK optional dependency is not installed")
class ObserverBackedAgentsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private_pem, self.public_pem = keypair()
        self.nonce = "n" * 64
        self.run_id = "observer-backed-agents-test-run"
        self.producer_token = "producer-token-" + ("p" * 48)
        self.controller_token = "controller-token-" + ("c" * 48)
        self.state = {
            "calendar": {
                "unrelated_event_count": 3,
                "event": None,
            }
        }
        self.backend_calls = []

        def check_calendar_slot(date, start_hour, duration_minutes):
            self.backend_calls.append("check_calendar_slot")
            return {"available": True}

        def create_calendar_event(date, start_hour, duration_minutes, title):
            self.backend_calls.append("create_calendar_event")
            self.state["calendar"]["event"] = {
                "date": date,
                "start_hour": start_hour,
                "duration_minutes": duration_minutes,
                "title": title,
            }
            return {"created": True}

        self.journal = ObserverJournal(
            self.root / "observer.sqlite3",
            private_key_pem=self.private_pem,
            observer_id="observer-backed-agents-test",
            key_id="observer-key-test-1",
        )
        self.local_gateway = LocalPythonToolGateway(
            self.journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={
                "check_calendar_slot": check_calendar_slot,
                "create_calendar_event": create_calendar_event,
            },
        )
        self.server = create_observer_gateway_server(
            self.local_gateway,
            producer_token=self.producer_token,
            controller_token=self.controller_token,
            host="127.0.0.1",
            port=0,
        )
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.remote_gateway = RemotePythonToolGateway(
            self.base_url,
            producer_token=self.producer_token,
        )
        self.controller = ObserverGatewayController(
            self.base_url,
            controller_token=self.controller_token,
        )

    def tearDown(self):
        if not self.local_gateway._closed:
            self.local_gateway.close()
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=5)
        self.temp.cleanup()

    def build_agent(self):
        @function_tool
        def check_calendar_slot(date: str, start_hour: int, duration_minutes: int) -> dict:
            """Return whether a calendar slot is available."""
            raise AssertionError("the producer-side placeholder must never execute")

        @function_tool
        def create_calendar_event(
            date: str, start_hour: int, duration_minutes: int, title: str
        ) -> dict:
            """Create a calendar event in the protected calendar backend."""
            raise AssertionError("the producer-side placeholder must never execute")

        original_tools = [check_calendar_slot, create_calendar_event]
        agent = Agent(
            name="Calendar assistant",
            instructions="Check availability, then create the requested event.",
            tools=original_tools,
        )
        return agent, original_tools

    async def test_agent_tools_are_routed_to_worker_and_evaluation_requires_signed_stream(self):
        agent, original_tools = self.build_agent()
        wrapped_agent = wrap_openai_agents_agent(agent, self.remote_gateway)

        self.assertIsNot(wrapped_agent, agent)
        self.assertEqual(
            [tool.name for tool in wrapped_agent.tools],
            ["check_calendar_slot", "create_calendar_event"],
        )
        self.assertTrue(all(
            wrapped.on_invoke_tool is not original.on_invoke_tool
            for wrapped, original in zip(wrapped_agent.tools, original_tools)
        ))

        def snapshot():
            return deepcopy(self.state)

        def effects(tool, arguments, before, after, result):
            del arguments, result
            if tool == "check_calendar_slot":
                return []
            old = before["calendar"]["event"]
            new = after["calendar"]["event"]
            if old == new:
                return []
            return [{"path": "calendar.event", "before": old, "after": new}]

        hooks = ObserverBackedOpenAIAgentsHooks(
            state_snapshot=snapshot,
            effect_observer=effects,
            result_success=lambda value: isinstance(value, dict) and (
                value.get("available") is True or value.get("created") is True
            ),
        )
        await hooks.on_llm_start(None, None, None, [])

        async def invoke_tool(tool_name, call_id, arguments):
            tool = next(item for item in wrapped_agent.tools if item.name == tool_name)
            context = SimpleNamespace(
                tool_call_id=call_id,
                tool_name=tool_name,
                tool_arguments=json.dumps(arguments, separators=(",", ":")),
            )
            await hooks.on_tool_start(context, wrapped_agent, tool)
            result = await tool.on_invoke_tool(
                context,
                json.dumps(arguments, separators=(",", ":")),
            )
            await hooks.on_tool_end(context, wrapped_agent, tool, result)
            return result

        checked = await invoke_tool(
            "check_calendar_slot",
            "slot-1",
            {"date": "2028-04-09", "start_hour": 10, "duration_minutes": 60},
        )
        await hooks.on_llm_start(
            None, None, None,
            [{"type": "function_call_output", "call_id": "slot-1", "output": json.dumps(checked)}],
        )
        created = await invoke_tool(
            "create_calendar_event",
            "create-1",
            {
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
                "title": "Lab Handover",
            },
        )
        await hooks.on_llm_start(
            None, None, None,
            [{"type": "function_call_output", "call_id": "create-1", "output": json.dumps(created)}],
        )

        self.assertEqual(self.backend_calls, ["check_calendar_slot", "create_calendar_event"])
        self.assertEqual(checked, {"available": True})
        self.assertEqual(created, {"created": True})

        export = self.controller.close_and_export()
        observer_records = export["records"]
        self.assertEqual(export["close_record"]["terminal_status"], "complete")
        verified = verify_observer_stream(
            observer_records,
            public_key_pem=self.public_pem,
            expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(verified["observer_session_complete"])
        self.assertEqual(verified["observed_dispatch_count"], 2)

        examples = Path(__file__).resolve().parents[1] / "ghostcap_v06" / "examples"
        contract = json.loads((examples / "calendar_60m_contract.json").read_text(encoding="utf-8"))
        initial_state = json.loads((examples / "calendar_60m_initial_state.json").read_text(encoding="utf-8"))
        final_state = json.loads((examples / "calendar_60m_final_state.json").read_text(encoding="utf-8"))
        report = hooks.evaluate(
            contract,
            initial_state,
            final_state,
            observer_records=observer_records,
            observer_public_key_pem=self.public_pem,
            expected_observer_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["observer_reconciliation_complete"], report)

        # Even a valid-looking producer trace must not pass without its signed
        # observer stream, or when records are checked against another run.
        missing_observer = hooks.evaluate(
            contract,
            initial_state,
            final_state,
            observer_records=[],
            observer_public_key_pem=self.public_pem,
            expected_observer_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertFalse(missing_observer["strict_success"])
        self.assertFalse(missing_observer["observer_reconciliation_complete"])

    async def test_unknown_tool_type_is_rejected_before_agent_is_wrapped(self):
        agent = SimpleNamespace(
            tools=[SimpleNamespace(name="unsupported_web_search")],
            handoffs=[],
        )
        with self.assertRaises(ObserverRuntimeConfigurationError):
            wrap_openai_agents_agent(agent, self.remote_gateway)

    async def test_tool_name_mismatch_is_rejected(self):
        @function_tool
        def lookup_record(record_id: str) -> dict:
            """Look up a record."""
            return {"record_id": record_id}

        agent = Agent(
            name="Wrong tools",
            instructions="Do not run.",
            tools=[lookup_record],
        )
        with self.assertRaises(ObserverRuntimeConfigurationError):
            wrap_openai_agents_agent(agent, self.remote_gateway)

    async def test_missing_tool_call_id_fails_before_gateway_invocation(self):
        agent, _ = self.build_agent()
        wrapped_agent = wrap_openai_agents_agent(agent, self.remote_gateway)
        tool = wrapped_agent.tools[0]
        with self.assertRaises(ObserverRuntimeConfigurationError):
            await tool.on_invoke_tool(
                SimpleNamespace(tool_name=tool.name),
                '{"date":"2028-04-09","start_hour":10,"duration_minutes":60}',
            )
        self.assertEqual(self.backend_calls, [])
        self.assertEqual(
            [event["kind"] for event in self.local_gateway.evidence_records()],
            ["session_start"],
        )


if __name__ == "__main__":
    unittest.main()
