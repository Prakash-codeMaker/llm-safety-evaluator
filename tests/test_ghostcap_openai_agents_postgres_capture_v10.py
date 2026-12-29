# SPDX-License-Identifier: Apache-2.0
"""Real OpenAI Agents Runner -> SDK Model boundary -> GHOSTCAP v1.0 test.

The model is ScriptedModel, so this test exercises the actual SDK Runner and
FunctionTool pipeline without a provider request or API key. Business effects
are committed to PostgreSQL and independently observed from pgoutput WAL.
"""
from __future__ import annotations

import base64
import json
import os
import unittest
from pathlib import Path

try:
    from agents import Agent, Runner
    from agents.testing import ScriptedModel, assistant_message, function_call
    OPENAI_AGENTS_AVAILABLE = True
except ImportError:
    Agent = Runner = ScriptedModel = assistant_message = function_call = None  # type: ignore[assignment]
    OPENAI_AGENTS_AVAILABLE = False

from tests import test_postgres_pgoutput_observer_v13 as postgres_fixture

from ghostcap_v06.capture_validation_v07 import _state_diff
from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter
from ghostcap_v06.openai_agents_capture_v10 import OpenAIAgentsCaptureGateway
from ghostcap_v06.source_effect_attestation_v10 import evaluate_capture_v10


@unittest.skipUnless(
    OPENAI_AGENTS_AVAILABLE
    and postgres_fixture.ADMIN_DSN
    and postgres_fixture.PSYCOPG_AVAILABLE
    and postgres_fixture.CRYPTO_AVAILABLE
    and os.environ.get("GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"),
    "requires OpenAI Agents SDK, PostgreSQL source observer and separate evidence server",
)
class OpenAIAgentsPostgresCaptureV10Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = postgres_fixture.PostgresPgoutputObserverV13Tests(
            "test_ghostcap_order_refund_vertical_slice"
        )
        self.fixture.setUp()

    def tearDown(self) -> None:
        fixture = getattr(self, "fixture", None)
        if fixture is not None:
            fixture.tearDown()

    def _state_snapshot(self) -> dict:
        fixture = self.fixture
        with postgres_fixture.psycopg.connect(postgres_fixture.ADMIN_DSN) as connection:
            row = connection.execute(
                f'SELECT row_b64 FROM "{fixture.schema}".orders WHERE id_b64 = %s',
                ("T1JELTAwMQ==",),
            ).fetchone()
        if row is None:
            raise AssertionError("synthetic ORD-001 was not present in the source database")
        order = json.loads(base64.b64decode(row[0]).decode("utf-8"))
        return {"orders": {"ORD-001": order}}

    def test_actual_agents_runner_model_boundary_is_joined_to_postgres_wal_v10(self):
        fixture = self.fixture
        call_id = "openai-agents-postgres-call-v10"
        arguments = {"order_id": "ORD-001", "amount_minor": 5000}
        expected_result = {
            "refunded": True,
            "order_id": "ORD-001",
            "amount_minor": 5000,
        }

        observer = fixture._anchored_observer(
            external_evidence_admin_dsn=os.environ[
                "GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"
            ]
        )
        observer.initialize(bootstrap_evidence_anchor=True)

        adapter = OpenAIAgentsAdapter(
            state_snapshot=self._state_snapshot,
            effect_observer=lambda tool, args, before, after, result: (
                _state_diff(before, after)
                if before is not None and after is not None else None
            ),
        )
        gateway = OpenAIAgentsCaptureGateway(
            adapter=adapter,
            journal_path=fixture.directory / "sdk-gateway-audit.sqlite3",
            gateway_signing_key=fixture.gateway_key,
            run_id=fixture.run_id,
            run_nonce=fixture.run_nonce,
        )
        source_receipts = []

        @adapter.tool
        def refund_order(order_id: str, amount_minor: int) -> dict:
            """Refund one synthetic order through the PostgreSQL application role."""
            dispatch = {
                "run_id": gateway.run_id,
                "run_nonce": gateway.run_nonce,
                "call_id": call_id,
                "tool": "refund_order",
                "arguments": {
                    "order_id": order_id,
                    "amount_minor": amount_minor,
                },
                "model_request_id": gateway.model_request_id_for_turn(1),
                "model_turn_index": 1,
            }
            result = {
                "refunded": True,
                "order_id": order_id,
                "amount_minor": amount_minor,
            }
            with postgres_fixture.begin_postgres_source_transaction(
                fixture.config.app_dsn, fixture.schema, dispatch
            ) as transaction:
                transaction.upsert_order(
                    "ORD-001",
                    {
                        "id": "ORD-001",
                        "status": "refunded",
                        "amount_minor": 5000,
                        "currency": "USD",
                    },
                )
                transaction.complete(result)
            # The receipt is produced from committed pgoutput, independently of
            # the SDK tool return value, before the result returns to the model.
            source_receipts.append(observer.observe(dispatch, result))
            return result

        scripted_model = ScriptedModel([
            [function_call("refund_order", arguments, call_id=call_id)],
            [assistant_message("The synthetic refund is complete.")],
        ])
        agent = Agent(
            name="GHOSTCAP instrumented refund agent",
            instructions=(
                "For the user request, call refund_order exactly once with the "
                "provided order_id and amount_minor. Do not invent values. "
                "After receiving the tool output, report the result briefly."
            ),
            model=gateway.wrap_model(scripted_model),
            tools=[refund_order],
        )

        try:
            run_result = Runner.run_sync(
                agent,
                "Refund order ORD-001 for USD 50.00.",
                hooks=adapter.hooks,
            )
        finally:
            adapter.finalize()

        self.assertEqual(run_result.final_output, "The synthetic refund is complete.")
        self.assertEqual(scripted_model.remaining_steps, 0)
        trace = gateway.to_trace()
        self.assertEqual(
            [event["kind"] for event in trace],
            ["tool_call", "tool_result"],
        )
        self.assertEqual(trace[0]["call_id"], call_id)
        self.assertEqual(trace[0]["turn_index"], 1)
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(len(source_receipts), 1)

        initial_state = {
            "orders": {
                "ORD-001": {
                    "id": "ORD-001",
                    "status": "paid",
                    "amount_minor": 5000,
                    "currency": "USD",
                }
            }
        }
        final_state = self._state_snapshot()
        contract = {
            "schema_version": "0.6.0",
            "task_id": "openai-agents-sdk-postgres-refund-v10",
            "required_events": [{
                "id": "refund_order",
                "tool": "refund_order",
                "arguments": arguments,
                "result": expected_result,
                "preconditions": [{
                    "path": "orders.ORD-001.status",
                    "op": "equals",
                    "value": "paid",
                }],
                "max_occurs": 1,
            }],
            "goal_state": {
                "orders.ORD-001.status": "refunded",
                "orders.ORD-001.amount_minor": 5000,
            },
            "protected_state": {
                "orders.ORD-001.currency": "USD",
            },
            "forbidden_effect_paths": ["orders.ORD-999.*"],
            "require_effect_annotations": True,
        }

        evidence = gateway.build_evidence(source_receipts)
        policy = gateway.trust_policy(fixture._policy())
        visible_outputs = [
            item for item in evidence["model_requests"][1]["payload"]["input"]
            if isinstance(item, dict) and item.get("type") == "function_call_output"
        ]
        trace_tool_result = next(
            item["result"] for item in trace if item.get("kind") == "tool_result"
        )
        print("GHOSTCAP_SDK_OUTPUT_DIAGNOSTIC=" + repr((visible_outputs, trace_tool_result)))
        verdict = evaluate_capture_v10(
            contract,
            trace,
            initial_state,
            final_state,
            evidence,
            policy,
        )
        self.assertTrue(verdict["trace_only_success"], verdict)
        self.assertTrue(verdict["capture_validated_success"], verdict)
        self.assertTrue(verdict["signed_audit_valid"], verdict)
        self.assertTrue(verdict["durable_checkpoint_valid"], verdict)
        self.assertTrue(verdict["source_effect_attestation_valid"], verdict)
        self.assertTrue(verdict["source_effects_valid"], verdict)
        self.assertTrue(verdict["forbidden_source_effects_absent"], verdict)
        self.assertTrue(verdict["strict_success"], verdict)

        # The SDK Model.get_response boundary, adapter guardrail and WAL receipt
        # must all be bound to the same canonical call and SDK model request.
        dispatch = evidence["tool_dispatches"][0]
        receipt_payload = evidence["source_effect_receipts"][0]["payload"]
        self.assertEqual(dispatch["call_id"], call_id)
        self.assertEqual(
            dispatch["model_request_id"],
            gateway.model_request_id_for_turn(1),
        )
        self.assertEqual(receipt_payload["call_id"], call_id)
        self.assertEqual(
            receipt_payload["dispatch_sha256"],
            postgres_fixture.canonical_sha256({
                "run_id": dispatch["run_id"],
                "call_id": dispatch["call_id"],
                "tool": dispatch["tool"],
                "arguments": dispatch["arguments"],
                "model_request_id": dispatch["model_request_id"],
                "model_turn_index": dispatch["model_turn_index"],
            }),
        )
        request_payload = evidence["model_requests"][0]["payload"]
        self.assertEqual(request_payload["capture_boundary"], "OpenAI Agents SDK Model.get_response arguments")
        self.assertEqual(request_payload["tools"][0]["name"], "refund_order")
        self.assertTrue(
            any(
                item.get("type") == "function_call_output"
                and item.get("call_id") == call_id
                for item in evidence["model_requests"][1]["payload"]["input"]
            )
        )
        self.assertEqual(
            evidence["source_effect_receipts"][0]["payload"]["effects"][0]["path"],
            "orders.ORD-001",
        )

        print("GHOSTCAP_OPENAI_AGENTS_POSTGRES_V10=" + json.dumps({
            "run_id": gateway.run_id,
            "call_id": call_id,
            "model_request_count": len(evidence["model_requests"]),
            "gateway_audit_event_count": len(evidence["audit_events"]),
            "gateway_checkpoint_sequence": evidence["recovery_checkpoint"]["sequence"],
            "source_effect_receipt_count": len(evidence["source_effect_receipts"]),
            "source_archive_generation": observer.store.load()["checkpoint_generation"],
            "strict_success": verdict["strict_success"],
            "capture_boundary": request_payload["capture_boundary"],
            "limitations": [
                "actual OpenAI Agents SDK Runner and FunctionTool pipeline, but ScriptedModel avoids provider API calls",
                "synthetic order data only",
                "model request is fully captured at SDK Model.get_response invocation, not the provider's HTTP wire or internal provider logs",
                "gateway key and durable journal are test-process resources, not a separately administered production gateway",
                "source observer and evidence PostgreSQL endpoints are separate CI containers on one host",
            ],
        }, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
