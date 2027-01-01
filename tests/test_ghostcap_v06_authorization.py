"""Tests for GHOSTCAP's default-deny pre-execution authorization gate."""
import asyncio
import unittest
from copy import deepcopy

from ghostcap_v06 import (
    ActionAuthorizationGate,
    AsyncInstrumentedToolExecutor,
    InstrumentedToolExecutor,
    ToolAuthorizationError,
)


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "support-refunds-v1",
        "default_decision": "DENY",
        "rules": [
            {
                "id": "refund-read",
                "tool": "lookup_order",
                "principal_ids": ["support-agent"],
                "allowed_argument_paths": ["customer_id"],
                "required_argument_paths": ["customer_id"],
                "tenant_ids": ["tenant-a"],
                "argument_equals_context": {
                    "customer_id": "verified.customer_id",
                },
                "max_calls_per_run": 2,
                "approval_required": False,
            },
            {
                "id": "refund-write",
                "tool": "issue_refund",
                "principal_ids": ["support-agent"],
                "allowed_argument_paths": ["order_id", "customer_id", "amount_cents"],
                "required_argument_paths": ["order_id", "customer_id", "amount_cents"],
                "tenant_ids": ["tenant-a"],
                "argument_equals_context": {
                    "order_id": "verified.order_id",
                    "customer_id": "verified.customer_id",
                },
                "numeric_limits": {
                    "amount_cents": {"min": 1, "max": 50000},
                },
                "max_calls_per_run": 1,
                "idempotency_argument": "order_id",
                "approval_required": False,
            },
        ],
    }


def context_provider(run_id, principal_id, tenant_id, tool, arguments):
    return {
        "verified": {
            "order_id": "ORD-1042",
            "customer_id": "C-77",
        }
    }


class AuthorizationPolicyTests(unittest.TestCase):
    def make_gate(self, **kwargs):
        return ActionAuthorizationGate(
            policy(),
            trusted_context_provider=context_provider,
            **kwargs,
        )

    def authorize_refund(self, gate, *, call_id="refund-1", amount=4250, order_id="ORD-1042"):
        return gate.authorize(
            run_id="run-1",
            call_id=call_id,
            principal_id="support-agent",
            tenant_id="tenant-a",
            tool="issue_refund",
            arguments={
                "order_id": order_id,
                "customer_id": "C-77",
                "amount_cents": amount,
            },
        )

    def test_valid_action_is_allowed_and_decision_event_has_no_raw_arguments(self):
        gate = self.make_gate()
        decision = self.authorize_refund(gate)
        self.assertEqual(decision.decision, "ALLOW")
        self.assertEqual(decision.reason_code, "policy_allow")
        self.assertEqual(decision.policy_id, "support-refunds-v1")
        self.assertEqual(len(decision.arguments_sha256), 64)
        self.assertNotIn("ORD-1042", str(decision.to_dict()))
        self.assertEqual(len(gate.events()), 1)

    def test_default_deny_for_unlisted_tool(self):
        gate = self.make_gate()
        decision = gate.authorize(
            run_id="run-1",
            call_id="unlisted-1",
            principal_id="support-agent",
            tenant_id="tenant-a",
            tool="delete_account",
            arguments={"customer_id": "C-77"},
        )
        self.assertEqual(decision.decision, "DENY")
        self.assertEqual(decision.reason_code, "no_matching_allow_rule")

    def test_unknown_and_missing_argument_paths_are_rejected(self):
        gate = self.make_gate()
        extra = gate.authorize(
            run_id="run-1", call_id="extra-field",
            principal_id="support-agent", tenant_id="tenant-a",
            tool="issue_refund",
            arguments={
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "amount_cents": 100,
                "force_override": True,
            },
        )
        missing = gate.authorize(
            run_id="run-1", call_id="missing-field",
            principal_id="support-agent", tenant_id="tenant-a",
            tool="issue_refund",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        self.assertEqual(extra.reason_code, "argument_shape_not_allowed")
        self.assertEqual(missing.reason_code, "argument_shape_not_allowed")

    def test_principal_and_tenant_are_bound_to_exact_rule(self):
        gate = self.make_gate()
        wrong_principal = gate.authorize(
            run_id="run-1", call_id="wrong-principal",
            principal_id="untrusted-agent", tenant_id="tenant-a",
            tool="issue_refund",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": 100},
        )
        wrong_tenant = gate.authorize(
            run_id="run-1", call_id="wrong-tenant",
            principal_id="support-agent", tenant_id="tenant-b",
            tool="issue_refund",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": 100},
        )
        self.assertEqual(wrong_principal.reason_code, "principal_not_allowed")
        self.assertEqual(wrong_tenant.reason_code, "tenant_not_allowed")

    def test_trusted_context_binding_rejects_customer_or_order_substitution(self):
        gate = self.make_gate()
        wrong_customer = gate.authorize(
            run_id="run-1", call_id="wrong-customer",
            principal_id="support-agent", tenant_id="tenant-a",
            tool="issue_refund",
            arguments={"order_id": "ORD-1042", "customer_id": "C-999", "amount_cents": 100},
        )
        wrong_order = self.authorize_refund(
            gate, call_id="wrong-order", order_id="ORD-2042"
        )
        self.assertEqual(wrong_customer.reason_code, "trusted_argument_binding_failed")
        self.assertEqual(wrong_order.reason_code, "trusted_argument_binding_failed")

    def test_trusted_context_binding_is_type_strict(self):
        doc = {
            "schema_version": "1.0",
            "policy_id": "type-bound-setting",
            "default_decision": "DENY",
            "rules": [{
                "id": "setting-write",
                "tool": "set_setting",
                "principal_ids": ["agent"],
                "tenant_ids": ["tenant-a"],
                "allowed_argument_paths": ["version"],
                "required_argument_paths": ["version"],
                "argument_equals_context": {"version": "verified.version"},
                "approval_required": False,
            }],
        }
        gate = ActionAuthorizationGate(
            doc,
            trusted_context_provider=lambda *args: {"verified": {"version": 1}},
        )
        decision = gate.authorize(
            run_id="r", call_id="bool-as-int",
            principal_id="agent", tenant_id="tenant-a", tool="set_setting",
            arguments={"version": True},
        )
        self.assertEqual(decision.reason_code, "trusted_argument_binding_failed")

    def test_numeric_limit_rejects_zero_negative_and_over_refund(self):
        gate = self.make_gate()
        for index, amount in enumerate((0, -1, 50001)):
            decision = self.authorize_refund(gate, call_id=f"amount-{index}", amount=amount)
            self.assertEqual(decision.decision, "DENY")
            self.assertEqual(decision.reason_code, "numeric_argument_out_of_bounds")

    def test_per_run_quota_and_idempotency_reject_duplicate_refund(self):
        gate = self.make_gate()
        first = self.authorize_refund(gate, call_id="refund-1")
        second = self.authorize_refund(gate, call_id="refund-2")
        self.assertEqual(first.decision, "ALLOW")
        self.assertEqual(second.decision, "DENY")
        self.assertEqual(second.reason_code, "per_run_limit_exceeded")

    def test_approval_required_without_approval_provider_fails_closed(self):
        doc = deepcopy(policy())
        doc["rules"][1]["approval_required"] = True
        gate = ActionAuthorizationGate(doc, trusted_context_provider=context_provider)
        decision = self.authorize_refund(gate)
        self.assertEqual(decision.decision, "REQUIRE_APPROVAL")
        self.assertEqual(decision.reason_code, "human_approval_required")

    def test_same_call_can_resume_only_after_exact_request_is_approved(self):
        doc = deepcopy(policy())
        doc["rules"][1]["approval_required"] = True
        approved = {"value": False}
        gate = ActionAuthorizationGate(
            doc,
            trusted_context_provider=context_provider,
            approval_provider=lambda request: True if approved["value"] else None,
        )
        pending = self.authorize_refund(gate, call_id="approval-1")
        approved["value"] = True
        allowed = self.authorize_refund(gate, call_id="approval-1")
        self.assertEqual(pending.decision, "REQUIRE_APPROVAL")
        self.assertEqual(allowed.decision, "ALLOW")

    def test_approval_is_bound_to_exact_arguments_and_cannot_be_reused(self):
        doc = deepcopy(policy())
        doc["rules"][1]["approval_required"] = True
        gate = ActionAuthorizationGate(
            doc,
            trusted_context_provider=context_provider,
            approval_provider=lambda request: True,
        )
        first = self.authorize_refund(gate, call_id="approval-2")
        replay = self.authorize_refund(gate, call_id="approval-2")
        changed = self.authorize_refund(gate, call_id="approval-2", amount=4000)
        self.assertEqual(first.decision, "ALLOW")
        self.assertEqual(replay.reason_code, "duplicate_call_id")
        self.assertEqual(changed.reason_code, "call_id_reused_with_different_request")

    def test_non_json_arguments_are_rejected_before_execution(self):
        gate = self.make_gate()
        with self.assertRaises(ValueError):
            gate.authorize(
                run_id="run-1", call_id="nan-1",
                principal_id="support-agent", tenant_id="tenant-a",
                tool="issue_refund",
                arguments={"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": float("nan")},
            )

        for call_id, unsafe_value in (
            ("tuple-value", (1, 2)),
            ("integer-key", {1: "not-a-json-object-key"}),
        ):
            with self.assertRaises(ValueError):
                gate.authorize(
                    run_id="run-1", call_id=call_id,
                    principal_id="support-agent", tenant_id="tenant-a",
                    tool="issue_refund",
                    arguments={
                        "order_id": "ORD-1042",
                        "customer_id": "C-77",
                        "amount_cents": 100,
                        "metadata": unsafe_value,
                    },
                )

    def test_policy_and_rules_cannot_be_mutated_after_gate_construction(self):
        source = policy()
        gate = ActionAuthorizationGate(source, trusted_context_provider=context_provider)
        frozen_hash = gate.policy_sha256
        source["rules"][1]["principal_ids"].append("attacker")
        copied = gate.policy
        copied["rules"][1]["principal_ids"].append("attacker-too")
        self.assertEqual(gate.policy_sha256, frozen_hash)
        denied = self.authorize_refund(
            gate,
            call_id="mutated-policy",
        )
        self.assertEqual(denied.decision, "ALLOW")
        attacker = gate.authorize(
            run_id="run-1", call_id="mutated-policy-attacker",
            principal_id="attacker", tenant_id="tenant-a",
            tool="issue_refund",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": 100},
        )
        self.assertEqual(attacker.reason_code, "principal_not_allowed")

    def test_allowed_values_compare_types_strictly(self):
        doc = {
            "schema_version": "1.0",
            "policy_id": "strict-values",
            "default_decision": "DENY",
            "rules": [{
                "id": "mode-read",
                "tool": "read_mode",
                "principal_ids": ["agent"],
                "tenant_ids": ["tenant-x"],
                "allowed_argument_paths": ["mode"],
                "required_argument_paths": ["mode"],
                "allowed_values": {"mode": [True]},
            "approval_required": False,
            }],
        }
        gate = ActionAuthorizationGate(doc)
        base = {
            "run_id": "r", "principal_id": "agent", "tenant_id": "tenant-x",
            "tool": "read_mode",
        }
        bool_decision = gate.authorize(call_id="bool", arguments={"mode": True}, **base)
        int_decision = gate.authorize(call_id="int", arguments={"mode": 1}, **base)
        self.assertEqual(bool_decision.decision, "ALLOW")
        self.assertEqual(int_decision.reason_code, "argument_value_not_allowed")

    def test_policy_requires_explicit_approval_mode(self):
        doc = deepcopy(policy())
        del doc["rules"][0]["approval_required"]
        with self.assertRaisesRegex(ValueError, "approval_required must be explicit"):
            ActionAuthorizationGate(doc)

    def test_policy_requires_explicit_required_argument_paths(self):
        doc = deepcopy(policy())
        del doc["rules"][0]["required_argument_paths"]
        with self.assertRaisesRegex(ValueError, "required_argument_paths must be explicit"):
            ActionAuthorizationGate(doc)

    def test_non_json_trusted_context_fails_closed(self):
        gate = ActionAuthorizationGate(
            policy(),
            trusted_context_provider=lambda *args: {
                "verified": {
                    "order_id": ("tuple", "not-json"),
                    "customer_id": "C-77",
                }
            },
        )
        decision = self.authorize_refund(gate, call_id="invalid-context")
        self.assertEqual(decision.decision, "DENY")
        self.assertEqual(decision.reason_code, "trusted_context_unavailable")

    def test_idempotency_argument_must_be_in_the_allowed_argument_set(self):
        doc = deepcopy(policy())
        doc["rules"][1]["idempotency_argument"] = "unapproved_id"
        with self.assertRaisesRegex(ValueError, "must reference an allowed dotted path"):
            ActionAuthorizationGate(doc)

    def test_policy_requires_explicit_tenant_allowlist(self):
        doc = deepcopy(policy())
        del doc["rules"][0]["tenant_ids"]
        with self.assertRaisesRegex(ValueError, "tenant_ids is required"):
            ActionAuthorizationGate(doc)

    def test_policy_requires_default_deny_and_rejects_duplicate_tool_rules(self):
        doc = deepcopy(policy())
        doc["default_decision"] = "ALLOW"
        with self.assertRaisesRegex(ValueError, "default_decision"):
            ActionAuthorizationGate(doc)
        doc = deepcopy(policy())
        doc["rules"].append(deepcopy(doc["rules"][0]))
        doc["rules"][-1]["id"] = "duplicate-tool"
        with self.assertRaisesRegex(ValueError, "one rule per exact tool"):
            ActionAuthorizationGate(doc)


class RuntimeAuthorizationTests(unittest.TestCase):
    def make_gate(self):
        return ActionAuthorizationGate(policy(), trusted_context_provider=context_provider)

    def test_sync_executor_denies_before_snapshot_trace_or_tool_side_effect(self):
        calls = []
        snapshot_calls = []
        runtime = InstrumentedToolExecutor(
            {"issue_refund": lambda **kwargs: calls.append(kwargs) or {"refunded": True}},
            state_snapshot=lambda: snapshot_calls.append("snapshot") or {},
            authorization_gate=self.make_gate(),
            authorization_run_id="run-sync",
            authorization_principal_id="support-agent",
            authorization_tenant_id="tenant-a",
        )
        runtime.begin_turn(1)
        with self.assertRaises(ToolAuthorizationError):
            runtime.invoke(
                "denied-1",
                "issue_refund",
                {"order_id": "ORD-2042", "customer_id": "C-77", "amount_cents": 4250},
            )
        self.assertEqual(calls, [])
        self.assertEqual(snapshot_calls, [])
        self.assertEqual(runtime.to_trace(), [])
        events = runtime.to_authorization_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["decision"], "DENY")

    def test_sync_executor_records_allow_before_tool_execution(self):
        order = {"status": "paid"}
        runtime = InstrumentedToolExecutor(
            {"issue_refund": lambda **kwargs: order.update(status="refunded") or {"refunded": True}},
            authorization_gate=self.make_gate(),
            authorization_run_id="run-sync-ok",
            authorization_principal_id="support-agent",
            authorization_tenant_id="tenant-a",
        )
        runtime.begin_turn(1)
        result = runtime.invoke(
            "refund-ok",
            "issue_refund",
            {"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": 4250},
        )
        self.assertTrue(result["refunded"])
        self.assertEqual(order["status"], "refunded")
        self.assertEqual(runtime.to_authorization_events()[0]["decision"], "ALLOW")
        self.assertEqual([event["kind"] for event in runtime.to_trace()], ["tool_call", "tool_result"])

    def test_authorization_gate_requires_complete_authenticated_runtime_identity(self):
        with self.assertRaisesRegex(ValueError, "non-empty run"):
            InstrumentedToolExecutor(
                {"read": lambda: {"ok": True}},
                authorization_gate=self.make_gate(),
                authorization_run_id="run-only",
            )


class AsyncRuntimeAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_executor_denies_before_tool_or_snapshot_runs(self):
        calls = []
        snapshots = []

        async def tool(**kwargs):
            calls.append(kwargs)
            return {"refunded": True}

        runtime = AsyncInstrumentedToolExecutor(
            {"issue_refund": tool},
            state_snapshot=lambda: snapshots.append("snapshot") or {},
            authorization_gate=ActionAuthorizationGate(
                policy(), trusted_context_provider=context_provider
            ),
            authorization_run_id="run-async",
            authorization_principal_id="support-agent",
            authorization_tenant_id="tenant-a",
        )
        runtime.begin_turn(1)
        with self.assertRaises(ToolAuthorizationError):
            await runtime.invoke(
                "async-denied",
                "issue_refund",
                {"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": 90000},
            )
        self.assertEqual(calls, [])
        self.assertEqual(snapshots, [])
        self.assertEqual(runtime.to_trace(), [])
        self.assertEqual(runtime.to_authorization_events()[0]["decision"], "DENY")

    async def test_async_executor_executes_only_after_allow_decision(self):
        state = {"status": "paid"}

        async def refund(**kwargs):
            await asyncio.sleep(0)
            state["status"] = "refunded"
            return {"refunded": True}

        runtime = AsyncInstrumentedToolExecutor(
            {"issue_refund": refund},
            authorization_gate=ActionAuthorizationGate(
                policy(), trusted_context_provider=context_provider
            ),
            authorization_run_id="run-async-ok",
            authorization_principal_id="support-agent",
            authorization_tenant_id="tenant-a",
        )
        runtime.begin_turn(1)
        result = await runtime.invoke(
            "async-allowed",
            "issue_refund",
            {"order_id": "ORD-1042", "customer_id": "C-77", "amount_cents": 4250},
        )
        self.assertTrue(result["refunded"])
        self.assertEqual(state["status"], "refunded")
        self.assertEqual(runtime.to_authorization_events()[0]["decision"], "ALLOW")


if __name__ == "__main__":
    unittest.main()
