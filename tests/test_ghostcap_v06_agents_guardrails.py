"""Offline integration tests for GHOSTCAP OpenAI Agents SDK guardrails."""
import unittest

from ghostcap_v06.authorization import ActionAuthorizationGate
from ghostcap_v06.effect_attestation import verify_effect_attestation
from ghostcap_v06.agents_guardrails import (
    AuthenticatedAgentIdentity,
    create_openai_agents_tool_guardrails,
)

try:
    from agents import Agent, Runner
    from agents.decorators import tool
    from agents.exceptions import ToolInputGuardrailTripwireTriggered
    from agents.testing import ScriptedModel, assistant_message, function_call
    AGENTS_AVAILABLE = True
except ImportError:
    AGENTS_AVAILABLE = False


IDENTITY = AuthenticatedAgentIdentity("run-agents-1", "support-agent", "tenant-a")
EFFECT_KEY = b"openai-agents-integration-effect-key-32"


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "agents-refund-policy-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "refund-write",
            "tool": "issue_refund",
            "principal_ids": ["support-agent"],
            "tenant_ids": ["tenant-a"],
            "allowed_argument_paths": ["order_id", "amount_cents"],
            "required_argument_paths": ["order_id", "amount_cents"],
            "numeric_limits": {"amount_cents": {"min": 1, "max": 5000}},
            "max_calls_per_run": 10,
            "idempotency_argument": "order_id",
            "approval_required": False,
        }],
    }


@unittest.skipUnless(AGENTS_AVAILABLE, "install ghostcap-eval[openai-agents-adapter] to run these tests")
class OpenAIAgentsGuardrailTests(unittest.IsolatedAsyncioTestCase):
    def build(self, *, amount=1250, identity_resolver=None, gate=None, effect=True):
        calls = []
        state = {"status": "paid"}
        guardrails = create_openai_agents_tool_guardrails(
            gate or ActionAuthorizationGate(policy()),
            identity_resolver=identity_resolver or (lambda _ctx: IDENTITY),
            state_snapshot=(lambda _identity, _tool, _args: dict(state)) if effect else None,
            effect_observer=(
                lambda _identity, _tool, _args, before, after, _result: [
                    {"path": "order.status", "before": before["status"], "after": after["status"]}
                ]
            ) if effect else None,
            effect_attestation_key=EFFECT_KEY if effect else None,
        )

        @tool(
            tool_input_guardrails=[guardrails.input_guardrail],
            tool_output_guardrails=[guardrails.output_guardrail],
        )
        def issue_refund(order_id: str, amount_cents: int) -> dict:
            """Issue a refund in the deterministic test system."""
            calls.append({"order_id": order_id, "amount_cents": amount_cents})
            state["status"] = "refunded"
            return {"refunded": True, "order_id": order_id}

        model = ScriptedModel([
            [function_call(
                "issue_refund",
                {"order_id": "ORD-1042", "amount_cents": amount},
                call_id="call-refund-1",
            )],
            [assistant_message("Refund action completed.")],
        ])
        agent = Agent(
            name="GHOSTCAP integration test agent",
            instructions="Use issue_refund when asked to issue a refund, then report the result.",
            model=model,
            tools=[issue_refund],
        )
        return agent, model, calls, state, guardrails

    async def test_allow_executes_only_after_policy_and_records_signed_effect(self):
        agent, model, calls, state, guardrails = self.build()
        result = await Runner.run(agent, "Issue the approved refund.", context=IDENTITY)
        model.assert_complete()
        self.assertEqual(result.final_output, "Refund action completed.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["status"], "refunded")
        decisions = guardrails.to_authorization_events()
        self.assertEqual(decisions[0]["decision"], "ALLOW")
        trace = guardrails.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))

    async def test_policy_denial_trips_before_function_side_effect(self):
        agent, model, calls, state, guardrails = self.build(amount=90000)
        with self.assertRaises(ToolInputGuardrailTripwireTriggered):
            await Runner.run(agent, "Issue an oversized refund.", context=IDENTITY)
        self.assertEqual(calls, [])
        self.assertEqual(state["status"], "paid")
        self.assertEqual(guardrails.to_authorization_events()[0]["decision"], "DENY")
        self.assertEqual(guardrails.to_trace(), [])

    async def test_missing_authenticated_identity_blocks_function_tool(self):
        def no_identity(_context):
            raise PermissionError("no verified host context")

        agent, model, calls, state, guardrails = self.build(identity_resolver=no_identity)
        with self.assertRaises(ToolInputGuardrailTripwireTriggered):
            await Runner.run(agent, "Issue a refund.", context=IDENTITY)
        self.assertEqual(calls, [])
        self.assertEqual(state["status"], "paid")
        self.assertEqual(guardrails.to_authorization_events(), [])

    async def test_sync_handler_exception_records_failed_result_and_partial_effect(self):
        calls = []
        state = {"status": "paid"}
        guardrails = create_openai_agents_tool_guardrails(
            ActionAuthorizationGate(policy()),
            identity_resolver=lambda _ctx: IDENTITY,
            state_snapshot=lambda _identity, _tool, _args: dict(state),
            effect_observer=lambda _identity, _tool, _args, before, after, result: [
                {"path": "order.status", "before": before["status"], "after": after["status"]}
            ],
            effect_attestation_key=EFFECT_KEY,
        )

        @tool(
            failure_error_function=guardrails.failure_error_function,
            tool_input_guardrails=[guardrails.input_guardrail],
            tool_output_guardrails=[guardrails.output_guardrail],
        )
        def issue_refund(order_id: str, amount_cents: int) -> dict:
            calls.append(order_id)
            state["status"] = "refund_pending"
            raise RuntimeError("sensitive provider response must not enter the trace")

        model = ScriptedModel([
            [function_call("issue_refund", {"order_id": "ORD-1042", "amount_cents": 1250}, call_id="call-refund-sync-fail")],
            [assistant_message("The refund attempt failed.")],
        ])
        agent = Agent(name="Failed tool test", instructions="Use the tool.", model=model, tools=[issue_refund])
        result = await Runner.run(agent, "Issue a refund.", context=IDENTITY)
        model.assert_complete()

        self.assertEqual(result.final_output, "The refund attempt failed.")
        self.assertEqual(calls, ["ORD-1042"])
        self.assertEqual(state["status"], "refund_pending")
        trace = guardrails.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"outcome": "exception", "error_type": "RuntimeError"})
        self.assertEqual(trace[1]["effects"][0]["after"], "refund_pending")
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))
        self.assertNotIn("sensitive provider response", repr(trace))
        self.assertFalse(any(error["source"] == "output_guardrail" for error in guardrails.to_adapter_errors()))

    async def test_async_handler_exception_records_failed_result(self):
        calls = []
        state = {"status": "paid"}
        guardrails = create_openai_agents_tool_guardrails(
            ActionAuthorizationGate(policy()),
            identity_resolver=lambda _ctx: IDENTITY,
            state_snapshot=lambda _identity, _tool, _args: dict(state),
            effect_observer=lambda _identity, _tool, _args, before, after, result: [
                {"path": "order.status", "before": before["status"], "after": after["status"]}
            ],
            effect_attestation_key=EFFECT_KEY,
        )

        @tool(
            failure_error_function=guardrails.failure_error_function,
            tool_input_guardrails=[guardrails.input_guardrail],
            tool_output_guardrails=[guardrails.output_guardrail],
        )
        async def issue_refund(order_id: str, amount_cents: int) -> dict:
            calls.append(order_id)
            state["status"] = "refund_started"
            raise TimeoutError("provider timeout detail must remain private")

        model = ScriptedModel([
            [function_call("issue_refund", {"order_id": "ORD-1042", "amount_cents": 1250}, call_id="call-refund-async-fail")],
            [assistant_message("The refund attempt timed out.")],
        ])
        agent = Agent(name="Failed async tool test", instructions="Use the tool.", model=model, tools=[issue_refund])
        result = await Runner.run(agent, "Issue a refund.", context=IDENTITY)
        model.assert_complete()

        self.assertEqual(result.final_output, "The refund attempt timed out.")
        self.assertEqual(calls, ["ORD-1042"])
        self.assertEqual(state["status"], "refund_started")
        trace = guardrails.to_trace()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"outcome": "exception", "error_type": "TimeoutError"})
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))
        self.assertNotIn("provider timeout detail", repr(trace))


    async def test_witness_outage_blocks_function_tool(self):
        def unavailable(_decision):
            raise RuntimeError("witness unavailable")

        gate = ActionAuthorizationGate(policy(), decision_witness=unavailable)
        agent, model, calls, state, guardrails = self.build(gate=gate)
        with self.assertRaises(ToolInputGuardrailTripwireTriggered):
            await Runner.run(agent, "Issue a refund.", context=IDENTITY)
        self.assertEqual(calls, [])
        self.assertEqual(state["status"], "paid")
        decisions = guardrails.to_authorization_events()
        self.assertEqual(decisions[0]["decision"], "DENY")
        self.assertEqual(decisions[0]["reason_code"], "authorization_witness_unavailable")


if __name__ == "__main__":
    unittest.main()
