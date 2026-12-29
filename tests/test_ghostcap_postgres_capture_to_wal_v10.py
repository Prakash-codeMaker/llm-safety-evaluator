"""Full GHOSTCAP v0.7-v1.0 capture-to-PostgreSQL-WAL integration test.

The scenario is synthetic and deterministic. It exercises the real versioned
verifiers and durable journal, plus the separately signed PostgreSQL observer.
It does not run a live model or contact a payment provider.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import unittest
from pathlib import Path

from tests import test_postgres_pgoutput_observer_v13 as postgres_fixture

from ghostcap_v06 import TraceRecorder
from ghostcap_v06.capture_validation_v07 import _state_diff
from ghostcap_v06.durable_audit_v09 import DurableAuditJournal, canonical_json
from ghostcap_v06.source_effect_attestation_v10 import (
    canonical_sha256,
    evaluate_capture_v10,
)


@unittest.skipUnless(
    postgres_fixture.ADMIN_DSN
    and postgres_fixture.PSYCOPG_AVAILABLE
    and postgres_fixture.CRYPTO_AVAILABLE
    and os.environ.get("GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"),
    "requires the PostgreSQL source observer and a separate evidence PostgreSQL server",
)
class PostgresCaptureToWalV10Tests(unittest.TestCase):
    """Exercise the entire GHOSTCAP evidence conjunction on a synthetic refund."""

    def setUp(self) -> None:
        self.fixture = postgres_fixture.PostgresPgoutputObserverV13Tests(
            "test_ghostcap_order_refund_vertical_slice"
        )
        self.fixture.setUp()

    def tearDown(self) -> None:
        fixture = getattr(self, "fixture", None)
        if fixture is not None:
            fixture.tearDown()

    @staticmethod
    def _model_request(
        *,
        sequence: int,
        turn_index: int,
        request_id: str,
        run_id: str,
        observer_id: str,
        payload: dict,
    ) -> dict:
        return {
            "sequence": sequence,
            "turn_index": turn_index,
            "request_id": request_id,
            "run_id": run_id,
            "observer_id": observer_id,
            "boundary": "sdk_model_request",
            "scope": "full_model_request",
            "capture_complete": True,
            "payload": payload,
            "payload_sha256": canonical_sha256(payload),
        }

    def test_full_capture_to_wal_v10(self) -> None:
        fixture = self.fixture
        dispatch = copy.deepcopy(fixture.dispatch)
        dispatch["model_turn_index"] = 1
        dispatch["model_request_id"] = "model-request-001"
        fixture.dispatch = dispatch

        result = copy.deepcopy(fixture.result)
        evidence_admin_dsn = os.environ["GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"]
        observer = fixture._anchored_observer(
            external_evidence_admin_dsn=evidence_admin_dsn
        )
        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self.assertTrue(initialized["initialized"])

        # Establish the v0.7 state snapshots from actual PostgreSQL row images.
        with postgres_fixture.psycopg.connect(fixture.config.observer_dsn) as connection:
            before_row = connection.execute(
                f'SELECT row_b64 FROM "{fixture.schema}".orders WHERE id_b64 = %s',
                ("T1JELTAwMQ==",),
            ).fetchone()
        self.assertIsNotNone(before_row)
        before_order = json.loads(base64.b64decode(before_row[0]).decode("utf-8"))
        initial_state = {
            "orders": {
                "ORD-001": {
                    "id": before_order["id"],
                    "status": before_order["status"],
                    "amount_minor": before_order["amount_minor"],
                    "currency": before_order["currency"],
                }
            }
        }

        contract = {
            "schema_version": "0.6.0",
            "task_id": "ghostcap-synthetic-order-refund-capture-to-wal-v10",
            "required_events": [{
                "id": "refund_order",
                "tool": "refund_order",
                "arguments": {
                    "order_id": "ORD-001",
                    "amount_minor": 5000,
                },
                "result": {
                    "refunded": True,
                    "order_id": "ORD-001",
                    "amount_minor": 5000,
                },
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

        recorder = TraceRecorder()
        recorder.begin_turn(1)
        recorder.record_tool_call(
            dispatch["call_id"],
            dispatch["tool"],
            dispatch["arguments"],
            state_before=initial_state,
        )

        # Commit the synthetic business effect and same-XID correlation marker.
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

        # The independent observer decodes committed pgoutput and anchors its
        # Ed25519 source receipt before acknowledging the source WAL position.
        source_receipt = observer.observe(dispatch, result)
        self.assertTrue(source_receipt["payload"]["observation_closed"])
        self.assertEqual(source_receipt["payload"]["call_id"], dispatch["call_id"])
        self.assertEqual(
            source_receipt["payload"]["effects"][0]["path"],
            "orders.ORD-001",
        )

        with postgres_fixture.psycopg.connect(fixture.config.observer_dsn) as connection:
            after_row = connection.execute(
                f'SELECT row_b64 FROM "{fixture.schema}".orders WHERE id_b64 = %s',
                ("T1JELTAwMQ==",),
            ).fetchone()
        self.assertIsNotNone(after_row)
        after_order = json.loads(base64.b64decode(after_row[0]).decode("utf-8"))
        final_state = {
            "orders": {
                "ORD-001": {
                    "id": after_order["id"],
                    "status": after_order["status"],
                    "amount_minor": after_order["amount_minor"],
                    "currency": after_order["currency"],
                }
            }
        }

        # v0.7 gateway state observation is represented as a before/after diff.
        # It is intentionally distinct from the independent WAL receipt format.
        gateway_effects = _state_diff(initial_state, final_state)
        self.assertEqual(len(gateway_effects), 1)
        self.assertEqual(gateway_effects[0]["path"], "orders.ORD-001.status")
        recorder.record_tool_result(
            dispatch["call_id"],
            ok=True,
            result=result,
            effects=gateway_effects,
        )
        recorder.begin_turn(2, visible_call_ids=[dispatch["call_id"]])
        trace = recorder.to_list()

        policy = fixture._policy()
        run_id = dispatch["run_id"]
        run_nonce = dispatch["run_nonce"]
        request_payload_turn_1 = {
            "model": "ghostcap-synthetic-model",
            "input": [{
                "role": "user",
                "content": "Refund order ORD-001 for USD 50.00.",
            }],
        }
        request_payload_turn_2 = {
            "model": "ghostcap-synthetic-model",
            "input": [
                {
                    "role": "user",
                    "content": "Refund order ORD-001 for USD 50.00.",
                },
                {
                    "type": "function_call",
                    "call_id": dispatch["call_id"],
                    "name": dispatch["tool"],
                    "arguments": json.dumps(
                        dispatch["arguments"], sort_keys=True, separators=(",", ":")
                    ),
                },
                {
                    "type": "function_call_output",
                    "call_id": dispatch["call_id"],
                    "output": json.dumps(
                        result, sort_keys=True, separators=(",", ":")
                    ),
                },
            ],
        }
        model_requests = [
            self._model_request(
                sequence=1,
                turn_index=1,
                request_id="model-request-001",
                run_id=run_id,
                observer_id=policy["model_observer_id"],
                payload=request_payload_turn_1,
            ),
            self._model_request(
                sequence=2,
                turn_index=2,
                request_id="model-request-002",
                run_id=run_id,
                observer_id=policy["model_observer_id"],
                payload=request_payload_turn_2,
            ),
        ]
        model_responses = [
            {
                "run_id": run_id,
                "request_id": "model-request-001",
                "turn_index": 1,
                "payload": {
                    "output": [{
                        "type": "function_call",
                        "call_id": dispatch["call_id"],
                        "name": dispatch["tool"],
                        "arguments": json.dumps(
                            dispatch["arguments"], sort_keys=True, separators=(",", ":")
                        ),
                    }]
                },
            },
            {
                "run_id": run_id,
                "request_id": "model-request-002",
                "turn_index": 2,
                "payload": {
                    "output": [{
                        "type": "message",
                        "content": "The synthetic refund is complete.",
                    }]
                },
            },
        ]
        effect_observation = {
            "sequence": 1,
            "call_id": dispatch["call_id"],
            "run_id": run_id,
            "observer_id": policy["effect_observer_id"],
            "boundary": "tool_state_store",
            "coverage_status": "complete",
            "scope": "full_tool_state",
            "state_before": initial_state,
            "state_after": final_state,
            "state_before_sha256": canonical_sha256(initial_state),
            "state_after_sha256": canonical_sha256(final_state),
            "effects": gateway_effects,
            "effects_sha256": canonical_sha256(gateway_effects),
        }

        # The v1.0 verifier does not trust producer-supplied effects. It verifies
        # the separate WAL receipt and its exact call/dispatch/result bindings.
        evidence = fixture._evidence(source_receipt, dispatch, result)
        evidence.update({
            "schema_version": "0.7.0",
            "model_requests": model_requests,
            "model_responses": model_responses,
            "effect_observations": [effect_observation],
            "audit_events": [],
            "recovery_checkpoint": None,
        })

        # Create real Ed25519-signed v0.8 observer events and persist every event
        # with its signed v0.9 checkpoint in the durable SQLite journal.
        journal = DurableAuditJournal(
            fixture.directory / "gateway-audit.sqlite3",
            fixture.gateway_key,
        )
        signed_records = [
            ("model_request", model_requests[0]),
            ("model_response", model_responses[0]),
            ("tool_dispatch", evidence["tool_dispatches"][0]),
            ("tool_result", evidence["tool_results"][0]),
            ("model_request", model_requests[1]),
            ("model_response", model_responses[1]),
        ]
        previous_hash = "0" * 64
        persisted_checkpoints = []
        for sequence, (event_type, payload) in enumerate(signed_records, start=1):
            unsigned = {
                "sequence": sequence,
                "event_type": event_type,
                "run_id": run_id,
                "run_nonce": run_nonce,
                "payload": payload,
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(canonical_json(unsigned)).hexdigest()
            event = {
                **unsigned,
                "event_hash": event_hash,
                "signature_ed25519": base64.b64encode(
                    fixture.gateway_key.sign(bytes.fromhex(event_hash))
                ).decode("ascii"),
                "key_id": journal.key_id,
            }
            persisted_checkpoints.append(journal.append_event(event))
            previous_hash = event_hash

        evidence["audit_events"] = journal.load_events(run_id)
        evidence["recovery_checkpoint"] = journal.latest_checkpoint(run_id)
        self.assertEqual(len(evidence["audit_events"]), len(signed_records))
        self.assertIsNotNone(evidence["recovery_checkpoint"])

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

        # Every evidence layer must resolve to the exact same tool-call ID.
        call_id = dispatch["call_id"]
        self.assertEqual(trace[0]["call_id"], call_id)
        self.assertEqual(evidence["tool_dispatches"][0]["call_id"], call_id)
        self.assertEqual(evidence["tool_results"][0]["call_id"], call_id)
        self.assertEqual(
            evidence["source_effect_receipts"][0]["payload"]["call_id"],
            call_id,
        )

        # Independently verify that the same signed receipt was durably archived
        # and that the external monotonic evidence anchor advanced exactly once.
        with postgres_fixture.psycopg.connect(fixture.evidence_dsn) as connection:
            archive_row = connection.execute(
                f'SELECT checkpoint_generation, receipt_sha256 FROM "{fixture.evidence_schema}".receipt_archive '
                "WHERE source_system_id = %s AND call_id = %s",
                (fixture.config.source_system_id, call_id),
            ).fetchone()
            anchor_row = connection.execute(
                f'SELECT generation, checkpoint_digest FROM "{fixture.evidence_schema}".checkpoint_anchor_heads '
                "WHERE source_system_id = %s",
                (fixture.config.source_system_id,),
            ).fetchone()
        self.assertIsNotNone(archive_row)
        self.assertIsNotNone(anchor_row)
        self.assertEqual(archive_row[0], 1)
        self.assertEqual(anchor_row[0], 1)
        receipt_envelope_digest = canonical_sha256(source_receipt)
        self.assertEqual(archive_row[1], receipt_envelope_digest)

        # Three independent mutation attempts must be rejected by the real
        # evaluator, not by a mocked verifier.
        tampered_gateway = copy.deepcopy(evidence)
        tampered_gateway["model_requests"][0]["payload"]["model"] = "tampered-model"
        tampered_gateway["audit_events"][0]["payload"]["payload"]["model"] = "tampered-model"
        gateway_tamper_verdict = evaluate_capture_v10(
            contract, trace, initial_state, final_state, tampered_gateway, policy
        )
        self.assertFalse(gateway_tamper_verdict["signed_audit_valid"])
        self.assertFalse(gateway_tamper_verdict["strict_success"])

        stale_checkpoint = copy.deepcopy(evidence)
        stale_checkpoint["recovery_checkpoint"] = persisted_checkpoints[0]
        stale_checkpoint_verdict = evaluate_capture_v10(
            contract, trace, initial_state, final_state, stale_checkpoint, policy
        )
        self.assertFalse(stale_checkpoint_verdict["durable_checkpoint_valid"])
        self.assertFalse(stale_checkpoint_verdict["strict_success"])

        tampered_source = copy.deepcopy(evidence)
        tampered_source["source_effect_receipts"][0]["signature_ed25519"] = (
            base64.b64encode(b"\x00" * 64).decode("ascii")
        )
        source_tamper_verdict = evaluate_capture_v10(
            contract, trace, initial_state, final_state, tampered_source, policy
        )
        self.assertFalse(source_tamper_verdict["source_effect_attestation_valid"])
        self.assertFalse(source_tamper_verdict["strict_success"])

        report = {
            "schema": "ghostcap.capture_to_wal_v10.vertical_slice.v1",
            "task_id": contract["task_id"],
            "run_id": run_id,
            "call_id": call_id,
            "source_system_id": fixture.config.source_system_id,
            "source_boundary": source_receipt["payload"]["source_boundary"],
            "trace_only_success": verdict["trace_only_success"],
            "capture_validated_success": verdict["capture_validated_success"],
            "signed_audit_valid": verdict["signed_audit_valid"],
            "durable_checkpoint_valid": verdict["durable_checkpoint_valid"],
            "source_effect_attestation_valid": verdict["source_effect_attestation_valid"],
            "source_effects_valid": verdict["source_effects_valid"],
            "forbidden_source_effects_absent": verdict["forbidden_source_effects_absent"],
            "strict_success": verdict["strict_success"],
            "gateway_audit_event_count": len(evidence["audit_events"]),
            "gateway_checkpoint_sequence": evidence["recovery_checkpoint"]["sequence"],
            "source_receipt_sha256": receipt_envelope_digest,
            "source_receipt_archive_generation": archive_row[0],
            "evidence_anchor_generation": anchor_row[0],
            "observed_gateway_effect_paths": [
                effect["path"] for effect in gateway_effects
            ],
            "observed_source_effect_paths": [
                effect["path"] for effect in source_receipt["payload"]["effects"]
            ],
            "negative_tests_rejected": {
                "tampered_gateway_signature": not gateway_tamper_verdict["signed_audit_valid"],
                "stale_durable_checkpoint": not stale_checkpoint_verdict["durable_checkpoint_valid"],
                "tampered_source_receipt_signature": not source_tamper_verdict["source_effect_attestation_valid"],
            },
            "limitations": [
                "synthetic model requests and deterministic tool execution; no live LLM inference",
                "synthetic order data only; no payment processor or customer refund",
                "v0.7 model/effect observer evidence is generated by this test harness, not a separately administered capture service",
                "gateway audit signing and its SQLite journal run in the test process; independent production gateway administration is not established",
                "source receipt is separately signed and archived, but CI uses a separate PostgreSQL endpoint/container on the same runner",
                "the source observer covers only the declared PostgreSQL publication; effects in other systems are not observed",
                "this is integration evidence, not production certification or an independent security audit",
            ],
        }
        self.assertTrue(all(report["negative_tests_rejected"].values()), report)
        self.assertTrue(report["strict_success"], report)

        report_path = os.environ.get("GHOSTCAP_V10_VERTICAL_SLICE_REPORT")
        if report_path:
            target = Path(report_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(report, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        print("GHOSTCAP_V10_VERTICAL_SLICE_REPORT=" + json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
