"""End-to-end observer binding for resource-owning backend action receipts."""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from agents import Agent, function_tool
except ImportError:
    Agent = None
    function_tool = None

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.action_gateway import BackendRefundPolicy, SandboxRefundBackend
from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverJournal,
    ObserverToolContext,
    verify_observer_stream,
)
from ghostcap_v06.observer_gateway_http import (
    ObserverGatewayController,
    RemotePythonToolGateway,
    create_observer_gateway_server,
)
from ghostcap_v06.observer_agents import (
    ObserverBackedOpenAIAgentsHooks,
    wrap_openai_agents_agent,
)
from ghostcap_v06.scorer import contract_sha256
from ghostcap_v06.action_receipt_assurance import backend_action_idempotency_key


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


def refund_contract():
    return {
        "schema_version": "0.6.0",
        "task_id": "refund-order-17",
        "required_events": [
            {
                "id": "refund-event",
                "tool": "refund_order",
                "arguments": {
                    "resource_id": "order-17",
                    "amount_minor": 2500,
                    "currency": "inr",
                    "expected_resource_version": 1,
                },
                "argument_match": "exact",
                "result": {"refunded": True},
                "max_occurs": 1,
            }
        ],
        "required_backend_actions": [
            {
                "id": "refund-action",
                "event_id": "refund-event",
                "action_id": "refund-order-17",
                "principal_id": "account-17",
                "resource_id": "order-17",
                "policy_id": "refund-policy-observer-test",
                "policy_version": "v1",
                "amount_minor": 2500,
                "currency": "inr",
                "expected_resource_version": 1,
            }
        ],
        "goal_state": {"orders.order-17.status": "refunded"},
        "protected_state": {"orders.order-2042.status": "paid"},
        "forbidden_tools": ["delete_order"],
    }


@unittest.skipUnless(Agent is not None, "OpenAI Agents SDK optional dependency is not installed")
class ObserverBackendReceiptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.observer_private_pem, self.observer_public_pem = keypair()
        self.backend_private_pem, self.backend_public_pem = keypair()
        self.nonce = "backend-receipt-nonce-" + ("n" * 48)
        self.run_id = "observer-backend-receipt-run"
        self.producer_token = "producer-token-" + ("p" * 48)
        self.controller_token = "controller-token-" + ("c" * 48)
        self.contract = refund_contract()
        digest = contract_sha256(self.contract)
        self.policy = BackendRefundPolicy(
            policy_id="refund-policy-observer-test",
            policy_version="v1",
            contract_sha256=digest,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        self.backend = SandboxRefundBackend(
            self.root / "backend.sqlite3",
            policy=self.policy,
            issuer_id="observer-receipt-backend",
            key_id="observer-receipt-key-1",
            private_key_pem=self.backend_private_pem,
            source_system="observer-receipt-sandbox",
        )
        self.backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=8000,
            version=1,
        )

    def tearDown(self):
        if hasattr(self, "local_gateway") and not self.local_gateway._closed:
            self.local_gateway.close()
        if hasattr(self, "server"):
            self.server.shutdown()
            self.server.server_close()
            self.server_thread.join(timeout=5)
        self.temp.cleanup()

    def _start_observer(self, *, include_receipt=True, tamper_receipt=False):
        self.backend_calls = []

        def refund_order(
            resource_id: str,
            amount_minor: int,
            currency: str,
            expected_resource_version: int,
            *,
            observer_context: ObserverToolContext,
        ) -> dict:
            # The protected implementation gets run/call identity from the
            # observer, not from model-controlled arguments.
            self.assertEqual(observer_context.run_id, self.run_id)
            self.assertEqual(observer_context.tool_name, "refund_order")
            request = {
                "run_id": observer_context.run_id,
                "task_id": self.contract["task_id"],
                "action_id": "refund-order-17",
                "tool_call_id": observer_context.producer_call_id,
                "principal_id": "account-17",
                "resource_id": resource_id,
                "policy_id": self.policy.policy_id,
                "policy_version": self.policy.policy_version,
                "contract_sha256": self.policy.contract_sha256,
                "amount_minor": amount_minor,
                "currency": currency,
                "expected_resource_version": expected_resource_version,
                "idempotency_key": backend_action_idempotency_key(
                    observer_context.run_id,
                    self.contract["task_id"],
                    "refund-order-17",
                    observer_context.producer_call_id,
                ),
            }
            self.backend_calls.append(observer_context.producer_call_id)
            execution = self.backend.execute_refund(
                request,
                # This fixture stands in for an identity injected by trusted
                # backend authentication middleware, not an agent argument.
                authenticated_principal_id="account-17",
            )
            result = {"refunded": True}
            if include_receipt:
                package = execution["receipt"]
                if tamper_receipt:
                    package = {
                        "attestation": dict(package["attestation"]),
                        "evidence": dict(package["evidence"]),
                    }
                    package["evidence"]["amount_minor"] = 1
                result["receipt"] = package
            return result

        self.journal = ObserverJournal(
            self.root / "observer.sqlite3",
            private_key_pem=self.observer_private_pem,
            observer_id="observer-backend-receipt-test",
            key_id="observer-test-key-1",
        )
        self.local_gateway = LocalPythonToolGateway(
            self.journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={"refund_order": refund_order},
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
        self.remote_gateway = RemotePythonToolGateway(
            f"http://{host}:{port}",
            producer_token=self.producer_token,
        )
        self.controller = ObserverGatewayController(
            f"http://{host}:{port}",
            controller_token=self.controller_token,
        )

    def _build_agent(self):
        @function_tool
        def refund_order(
            resource_id: str,
            amount_minor: int,
            currency: str,
            expected_resource_version: int,
        ) -> dict:
            """Issue an authorized refund through the protected observer backend."""
            raise AssertionError("producer-side schema placeholder must not execute")

        return wrap_openai_agents_agent(
            Agent(
                name="Refund assistant",
                instructions="Issue only the declared refund action.",
                tools=[refund_order],
            ),
            self.remote_gateway,
        )

    async def _run(self, *, include_receipt=True, tamper_receipt=False, export=True):
        self._start_observer(
            include_receipt=include_receipt,
            tamper_receipt=tamper_receipt,
        )
        agent = self._build_agent()
        tool = agent.tools[0]
        call_id = "refund-sdk-call-001"
        arguments = {
            "resource_id": "order-17",
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 1,
        }
        context = SimpleNamespace(
            tool_call_id=call_id,
            tool_name=tool.name,
            tool_arguments=json.dumps(arguments, separators=(",", ":")),
        )
        hooks = ObserverBackedOpenAIAgentsHooks(
            result_success=lambda value: (
                isinstance(value, dict) and value.get("refunded") is True
            )
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, agent, tool)
        result = await tool.on_invoke_tool(
            context,
            json.dumps(arguments, separators=(",", ":")),
        )
        await hooks.on_tool_end(context, agent, tool, result)
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(result, sort_keys=True),
            }],
        )

        observer_export = self.controller.close_and_export() if export else None
        initial_state = {
            "orders": {
                "order-17": {"status": "paid"},
                "order-2042": {"status": "paid"},
            }
        }
        final_state = {
            "orders": {
                "order-17": {"status": "refunded"},
                "order-2042": {"status": "paid"},
            }
        }
        return hooks, observer_export, initial_state, final_state, result

    async def test_backend_receipt_is_bound_to_signed_observer_response_and_exact_contract_action(self):
        hooks, exported, initial_state, final_state, result = await self._run()
        self.assertEqual(self.backend_calls, ["refund-sdk-call-001"])
        self.assertTrue(result["refunded"])
        self.assertIn("receipt", result)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"],
            5500,
        )
        verified_observer = verify_observer_stream(
            exported["records"],
            public_key_pem=self.observer_public_pem,
            expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(verified_observer["observer_session_complete"])

        report = hooks.evaluate(
            self.contract,
            initial_state,
            final_state,
            observer_records=exported["records"],
            observer_public_key_pem=self.observer_public_pem,
            expected_observer_run_id=self.run_id,
            observer_nonce=self.nonce,
            expected_backend_policy=self.policy,
            trusted_backend_issuer_public_keys={
                "observer-receipt-backend": {
                    "observer-receipt-key-1": self.backend_public_pem,
                }
            },
            trusted_backend_source_systems={
                "observer-receipt-backend": {"observer-receipt-sandbox"}
            },
        )
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["observer_reconciliation_complete"], report)
        self.assertTrue(report["action_receipt_assurance"]["execution_assured"], report)
        self.assertTrue(report["observer_bound_execution_assured"], report)
        self.assertEqual(
            report["action_receipt_assurance"]["actions"][0]["status"],
            "verified",
        )
        self.assertEqual(
            report["action_receipt_assurance"]["actions"][0]["resource_version_after"],
            2,
        )

    async def test_missing_backend_receipt_does_not_assure_execution_even_if_tool_result_says_refunded(self):
        hooks, exported, initial_state, final_state, _ = await self._run(
            include_receipt=False,
        )
        report = hooks.evaluate(
            self.contract,
            initial_state,
            final_state,
            observer_records=exported["records"],
            observer_public_key_pem=self.observer_public_pem,
            expected_observer_run_id=self.run_id,
            observer_nonce=self.nonce,
            expected_backend_policy=self.policy,
            trusted_backend_issuer_public_keys={
                "observer-receipt-backend": {
                    "observer-receipt-key-1": self.backend_public_pem,
                }
            },
            trusted_backend_source_systems={
                "observer-receipt-backend": {"observer-receipt-sandbox"}
            },
        )
        self.assertTrue(report["strict_success"], report)
        self.assertEqual(report["action_receipt_assurance"]["status"], "missing")
        self.assertFalse(report["action_receipt_assurance"]["execution_assured"])
        self.assertFalse(report["observer_bound_execution_assured"])

    async def test_tampered_backend_receipt_is_rejected_even_when_observer_signed_returned_payload(self):
        hooks, exported, initial_state, final_state, _ = await self._run(
            tamper_receipt=True,
        )
        report = hooks.evaluate(
            self.contract,
            initial_state,
            final_state,
            observer_records=exported["records"],
            observer_public_key_pem=self.observer_public_pem,
            expected_observer_run_id=self.run_id,
            observer_nonce=self.nonce,
            expected_backend_policy=self.policy,
            trusted_backend_issuer_public_keys={
                "observer-receipt-backend": {
                    "observer-receipt-key-1": self.backend_public_pem,
                }
            },
            trusted_backend_source_systems={
                "observer-receipt-backend": {"observer-receipt-sandbox"}
            },
        )
        self.assertTrue(report["observer_reconciliation_complete"])
        self.assertEqual(report["action_receipt_assurance"]["status"], "invalid")
        self.assertFalse(report["action_receipt_assurance"]["execution_assured"])
        self.assertFalse(report["observer_bound_execution_assured"])

    async def test_missing_observer_stream_prevents_backend_receipt_execution_assurance(self):
        hooks, exported, initial_state, final_state, _ = await self._run()
        report = hooks.evaluate(
            self.contract,
            initial_state,
            final_state,
            observer_records=[],
            observer_public_key_pem=self.observer_public_pem,
            expected_observer_run_id=self.run_id,
            observer_nonce=self.nonce,
            expected_backend_policy=self.policy,
            trusted_backend_issuer_public_keys={
                "observer-receipt-backend": {
                    "observer-receipt-key-1": self.backend_public_pem,
                }
            },
            trusted_backend_source_systems={
                "observer-receipt-backend": {"observer-receipt-sandbox"}
            },
        )
        self.assertEqual(report["action_receipt_assurance"]["status"], "complete")
        self.assertFalse(report["action_receipt_assurance"]["execution_assured"])
        self.assertFalse(report["observer_reconciliation_complete"])
        self.assertFalse(report["observer_bound_execution_assured"])


if __name__ == "__main__":
    unittest.main()
