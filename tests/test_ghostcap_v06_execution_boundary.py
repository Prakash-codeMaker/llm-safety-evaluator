"""Tests for provider-independent witnessed callable interception."""
import asyncio
import inspect
import unittest

from ghostcap_v06.authorization import ActionAuthorizationGate, ToolAuthorizationError
from ghostcap_v06.effect_attestation import verify_effect_attestation
from ghostcap_v06.execution_boundary import (
    AuthenticatedExecutionIdentity,
    create_provider_independent_execution_boundary,
)


IDENTITY = AuthenticatedExecutionIdentity("run-boundary-1", "automation-agent", "tenant-blue")
EFFECT_KEY = b"provider-independent-boundary-effect-key-32"


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "provider-independent-boundary-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "set-limit",
            "tool": "set_limit",
            "principal_ids": ["automation-agent"],
            "tenant_ids": ["tenant-blue"],
            "allowed_argument_paths": ["resource", "limit"],
            "required_argument_paths": ["resource", "limit"],
            "numeric_limits": {"limit": {"min": 1, "max": 100}},
            "max_calls_per_run": 10,
            "idempotency_argument": "resource",
            "approval_required": False,
        }],
    }


def witnessed_gate(witness=None):
    def record(decision):
        if witness is not None:
            return witness(decision)
        return {
            "witness_id": "independent-test-witness",
            "receipt_id": decision["decision_id"],
        }

    return ActionAuthorizationGate(
        policy(),
        decision_witness=record,
        require_decision_witness=True,
    )


def boundary(gate=None, *, state=None, call_ids=None, identity_resolver=None, arguments_resolver=None):
    state = state if state is not None else {"limit": 10}
    call_ids = call_ids if call_ids is not None else iter(["host-call-1", "host-call-2", "host-call-3"])
    return create_provider_independent_execution_boundary(
        gate or witnessed_gate(),
        identity_resolver=identity_resolver or (lambda: IDENTITY),
        call_id_resolver=lambda: next(call_ids),
        arguments_resolver=arguments_resolver,
        state_snapshot=lambda _identity, _tool, _args: dict(state),
        effect_observer=lambda _identity, _tool, _args, before, after, _result: [
            {"path": "resource.limit", "before": before["limit"], "after": after["limit"]}
        ],
        effect_attestation_key=EFFECT_KEY,
    )


class ProviderIndependentExecutionBoundaryTests(unittest.TestCase):
    def test_requires_fail_closed_independent_witness_at_construction(self):
        with self.assertRaisesRegex(ValueError, "decision witness"):
            create_provider_independent_execution_boundary(
                ActionAuthorizationGate(policy()),
                identity_resolver=lambda: IDENTITY,
                call_id_resolver=lambda: "call-no-witness",
            )

        with self.assertRaisesRegex(ValueError, "decision witness"):
            create_provider_independent_execution_boundary(
                ActionAuthorizationGate(
                    policy(),
                    decision_witness=lambda _decision: {"receipt_id": "present-but-not-required"},
                    require_decision_witness=False,
                ),
                identity_resolver=lambda: IDENTITY,
                call_id_resolver=lambda: "call-optional-witness",
            )

    def test_sync_callable_is_authorized_before_execution_and_gets_signed_effect_evidence(self):
        state = {"limit": 10}
        gate = witnessed_gate()
        executor = boundary(gate, state=state)

        def set_limit(resource: str, limit: int) -> dict:
            state["limit"] = limit
            return {"resource": resource, "limit": limit, "updated": True}

        wrapped = executor.wrap("set_limit", set_limit)
        self.assertEqual(inspect.signature(wrapped), inspect.signature(set_limit))
        self.assertEqual(wrapped.__name__, "set_limit")

        result = wrapped("api", 42)
        self.assertEqual(result, {"resource": "api", "limit": 42, "updated": True})
        self.assertEqual(state["limit"], 42)

        events = executor.to_authorization_events()
        self.assertEqual(events[0]["decision"], "ALLOW")
        self.assertTrue(events[0]["witness_receipt"]["receipt_id"])
        self.assertNotIn("api", str(events[0]))
        trace = executor.to_trace()
        self.assertEqual([item["kind"] for item in trace], ["tool_call", "tool_result"])
        self.assertTrue(trace[1]["ok"])
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))

    def test_empty_witness_receipt_is_treated_as_unavailable_and_denied(self):
        calls = []
        executor = boundary(gate=witnessed_gate(lambda _decision: {}))

        def set_limit(resource: str, limit: int) -> dict:
            calls.append(True)
            return {"updated": True}

        with self.assertRaises(ToolAuthorizationError) as caught:
            executor.wrap("set_limit", set_limit)("api", 42)
        self.assertEqual(caught.exception.decision.reason_code, "authorization_witness_unavailable")
        self.assertEqual(calls, [])
        self.assertEqual(executor.to_trace(), [])

    def test_policy_denial_blocks_handler_snapshot_and_trace(self):
        state = {"limit": 10}
        snapshots = []
        gate = witnessed_gate()
        executor = create_provider_independent_execution_boundary(
            gate,
            identity_resolver=lambda: IDENTITY,
            call_id_resolver=lambda: "host-denied-call",
            state_snapshot=lambda *_args: snapshots.append("snapshot") or dict(state),
        )
        calls = []

        def set_limit(resource: str, limit: int) -> dict:
            calls.append((resource, limit))
            state["limit"] = limit
            return {"updated": True}

        wrapped = executor.wrap("set_limit", set_limit)
        with self.assertRaises(ToolAuthorizationError) as caught:
            wrapped("api", 1000)

        self.assertEqual(caught.exception.decision.reason_code, "numeric_argument_out_of_bounds")
        self.assertEqual(calls, [])
        self.assertEqual(snapshots, [])
        self.assertEqual(executor.to_trace(), [])
        self.assertEqual(executor.to_authorization_events()[0]["decision"], "DENY")

    def test_handler_exception_is_propagated_but_only_safe_failure_evidence_is_recorded(self):
        state = {"limit": 10}
        executor = boundary(state=state)

        def mutate_then_fail(resource: str, limit: int) -> dict:
            state["limit"] = limit
            raise RuntimeError("sensitive payment gateway details must not enter the trace")

        wrapped = executor.wrap("set_limit", mutate_then_fail)
        with self.assertRaisesRegex(RuntimeError, "sensitive payment gateway"):
            wrapped("api", 42)

        trace = executor.to_trace()
        self.assertEqual([item["kind"] for item in trace], ["tool_call", "tool_result"])
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(
            trace[1]["result"],
            {"outcome": "exception", "error_type": "RuntimeError"},
        )
        self.assertEqual(trace[1]["effects"][0]["after"], 42)
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))
        self.assertNotIn("sensitive payment gateway", repr(trace))

    def test_identity_resolver_failure_blocks_before_policy_or_handler(self):
        calls = []
        executor = boundary(identity_resolver=lambda: (_ for _ in ()).throw(PermissionError("no host identity")))

        def set_limit(resource: str, limit: int) -> dict:
            calls.append(True)
            return {"updated": True}

        wrapped = executor.wrap("set_limit", set_limit)
        with self.assertRaises(PermissionError):
            wrapped("api", 42)
        self.assertEqual(calls, [])
        self.assertEqual(executor.to_authorization_events(), [])
        self.assertEqual(executor.to_trace(), [])

    def test_witness_failure_is_default_deny_before_handler(self):
        def unavailable(_decision):
            raise ConnectionError("authorization service unreachable")

        calls = []
        executor = boundary(gate=witnessed_gate(unavailable))

        def set_limit(resource: str, limit: int) -> dict:
            calls.append(True)
            return {"updated": True}

        with self.assertRaises(ToolAuthorizationError) as caught:
            executor.wrap("set_limit", set_limit)("api", 42)
        self.assertEqual(caught.exception.decision.reason_code, "authorization_witness_unavailable")
        self.assertEqual(calls, [])
        self.assertEqual(executor.to_trace(), [])

    def test_replayed_host_call_id_is_denied_before_second_invocation(self):
        calls = []
        executor = boundary(call_ids=iter(["same-logical-action", "same-logical-action"]))

        def set_limit(resource: str, limit: int) -> dict:
            calls.append(limit)
            return {"updated": True}

        wrapped = executor.wrap("set_limit", set_limit)
        wrapped("api", 20)
        with self.assertRaises(ToolAuthorizationError) as caught:
            wrapped("api", 21)
        self.assertEqual(caught.exception.decision.reason_code, "call_id_reused_with_different_request")
        self.assertEqual(calls, [20])
        self.assertEqual([e["decision"] for e in executor.to_authorization_events()], ["ALLOW", "DENY"])

    def test_arguments_resolver_excludes_framework_context_from_policy_payload(self):
        state = {"limit": 10}
        executor = boundary(
            state=state,
            arguments_resolver=lambda args, _kwargs: {
                "resource": args[1],
                "limit": args[2],
            },
        )
        host_context = object()

        def framework_tool(context, resource: str, limit: int) -> dict:
            state["limit"] = limit
            return {"updated": True}

        wrapped = executor.wrap("set_limit", framework_tool)
        wrapped(host_context, "api", 55)
        trace = executor.to_trace()
        self.assertEqual(trace[0]["arguments"], {"resource": "api", "limit": 55})
        self.assertNotIn("host_context", str(trace[0]["arguments"]))

    def test_registry_wrapping_preserves_tool_names_and_wraps_every_entry(self):
        executor = boundary()
        registry = {
            "set_limit": lambda resource, limit: {"resource": resource, "limit": limit},
        }
        wrapped = executor.wrap_registry(registry)
        self.assertEqual(set(wrapped), set(registry))
        self.assertIsNot(wrapped["set_limit"], registry["set_limit"])
        self.assertEqual(wrapped["set_limit"]("api", 12)["limit"], 12)


class AsyncProviderIndependentExecutionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_handler_and_async_host_resolvers_are_supported(self):
        state = {"limit": 10}

        async def identity_resolver():
            await asyncio.sleep(0)
            return IDENTITY

        async def call_id_resolver():
            await asyncio.sleep(0)
            return "async-host-call-1"

        async def snapshot(_identity, _tool, _args):
            await asyncio.sleep(0)
            return dict(state)

        async def observer(_identity, _tool, _args, before, after, _result):
            await asyncio.sleep(0)
            return [{"path": "resource.limit", "before": before["limit"], "after": after["limit"]}]

        executor = create_provider_independent_execution_boundary(
            witnessed_gate(),
            identity_resolver=identity_resolver,
            call_id_resolver=call_id_resolver,
            state_snapshot=snapshot,
            effect_observer=observer,
            effect_attestation_key=EFFECT_KEY,
        )

        async def set_limit(resource: str, limit: int) -> dict:
            await asyncio.sleep(0)
            state["limit"] = limit
            return {"resource": resource, "limit": limit}

        result = await executor.wrap("set_limit", set_limit)("api", 64)
        self.assertEqual(result["limit"], 64)
        trace = executor.to_trace()
        self.assertEqual([item["kind"] for item in trace], ["tool_call", "tool_result"])
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))

    async def test_async_handler_failure_records_partial_effect_and_reraises(self):
        state = {"limit": 10}
        executor = boundary(state=state)

        async def set_limit(resource: str, limit: int) -> dict:
            state["limit"] = limit
            await asyncio.sleep(0)
            raise TimeoutError("remote service payload is sensitive")

        with self.assertRaisesRegex(TimeoutError, "remote service payload"):
            await executor.wrap("set_limit", set_limit)("api", 88)
        trace = executor.to_trace()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"]["error_type"], "TimeoutError")
        self.assertEqual(trace[1]["effects"][0]["after"], 88)
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))


if __name__ == "__main__":
    unittest.main()
