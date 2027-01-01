"""Transactional outbox atomicity, stable provider idempotency and reconciliation tests."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import unittest
import uuid

from ghostcap_v06.context_attestation import canonical_json
from ghostcap_v06.external_effects import (
    AmbiguousProviderOutcome,
    ExternalEffectOutboxConflict,
    ExternalEffectOutboxStateConflict,
    ExternalEffectWorker,
    ProviderExecutionResult,
    ProviderLookupResult,
    ProviderPermanentError,
    ProviderRetryableError,
    SQLiteExternalEffectOutbox,
    enqueue_external_effect,
    install_external_effect_outbox_schema,
)
from ghostcap_v06.sqlite_effect_store import (
    SQLiteEffectIdentity,
    SQLiteTransactionalEffectStore,
)


class FakeProvider:
    def __init__(self):
        self.execute_outcomes = []
        self.lookup_outcomes = []
        self.execute_keys = []
        self.lookup_keys = []

    def execute(self, *, operation, payload, idempotency_key):
        self.execute_keys.append(idempotency_key)
        outcome = self.execute_outcomes.pop(0) if self.execute_outcomes else ProviderExecutionResult(
            provider_reference="provider-ref-1",
            response={"accepted": True, "operation": operation, "payload": payload},
        )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def lookup_by_idempotency_key(self, *, operation, idempotency_key, payload):
        self.lookup_keys.append(idempotency_key)
        outcome = self.lookup_outcomes.pop(0) if self.lookup_outcomes else ProviderLookupResult("UNKNOWN")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class ExternalEffectOutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ghostcap-outbox-")
        self.database = os.path.join(self.temp.name, "system-of-record.sqlite3")
        self.private = __import__(
            "cryptography.hazmat.primitives.asymmetric.ed25519",
            fromlist=["Ed25519PrivateKey"],
        ).Ed25519PrivateKey.generate()
        from cryptography.hazmat.primitives import serialization
        self.private_pem = self.private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        self.store = SQLiteTransactionalEffectStore(
            dsn=self.database,
            database_id="outbox-test-db",
            issuer_id="outbox-test-service",
            key_id="outbox-test-key",
            private_key_pem=self.private_pem,
            authorization_verifier=lambda _decision: True,
        )
        connection = sqlite3.connect(self.database)
        try:
            self.store.install_schema(connection)
            install_external_effect_outbox_schema(connection)
            connection.execute(
                "CREATE TABLE orders (tenant_id TEXT, order_id TEXT, remaining_cents INTEGER, "
                "status TEXT, PRIMARY KEY (tenant_id, order_id))"
            )
            connection.execute(
                "INSERT INTO orders VALUES ('tenant-a', 'ORD-1', 1000, 'authorized')"
            )
            connection.commit()
        finally:
            connection.close()
        self.outbox = SQLiteExternalEffectOutbox(self.database)
        self.identity = SQLiteEffectIdentity(
            run_id="run-" + uuid.uuid4().hex,
            principal_id="support-agent",
            tenant_id="tenant-a",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _execute_local_effect(
        self,
        *,
        call_id=None,
        effect_key=None,
        provider_key=None,
        amount=100,
        fail_after_enqueue=False,
    ):
        call_id = call_id or "call-" + uuid.uuid4().hex
        effect_key = effect_key or "local-effect-" + uuid.uuid4().hex
        provider_key = provider_key or "provider-effect-" + uuid.uuid4().hex
        args = {
            "order_id": "ORD-1",
            "amount_cents": amount,
            "effect_key": effect_key,
            "provider_idempotency_key": provider_key,
        }
        decision = {
            "decision_id": "decision-" + call_id,
            "decision": "ALLOW",
            "run_id": self.identity.run_id,
            "principal_id": self.identity.principal_id,
            "tenant_id": self.identity.tenant_id,
            "call_id": call_id,
            "tool": "issue_refund_and_notify",
            "arguments_sha256": hashlib.sha256(canonical_json(args)).hexdigest(),
            "policy_sha256": "a" * 64,
            "witness_receipt": {"receipt_id": "witness-" + call_id, "signature": "fixture"},
        }

        def snapshot(tx, identity, _tool, arguments):
            row = tx.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id=? AND order_id=?",
                (identity.tenant_id, arguments["order_id"]),
            ).fetchone()
            return {"remaining_cents": row[0], "status": row[1]}

        def execute(tx, identity, tool, arguments):
            row = tx.execute(
                "UPDATE orders SET remaining_cents=remaining_cents-?, status='refunded' "
                "WHERE tenant_id=? AND order_id=? RETURNING remaining_cents",
                (arguments["amount_cents"], identity.tenant_id, arguments["order_id"]),
            ).fetchone()
            queued = enqueue_external_effect(
                tx,
                identity=identity,
                call_id=call_id,
                tool=tool,
                provider="test-payments",
                operation="capture_refund",
                idempotency_key=arguments["provider_idempotency_key"],
                payload={
                    "order_id": arguments["order_id"],
                    "refund_cents": arguments["amount_cents"],
                },
            )
            if fail_after_enqueue:
                raise RuntimeError("simulate local transaction failure")
            return {
                "remaining_cents": row[0],
                "outbox_id": queued.outbox_id,
            }

        def observe(_tx, _identity, _tool, _args, before, after, _result):
            return [{
                "path": "orders.remaining_cents",
                "before": before["remaining_cents"],
                "after": after["remaining_cents"],
            }]

        result = self.store.execute_once(
            identity=self.identity,
            call_id=call_id,
            tool="issue_refund_and_notify",
            idempotency_key=effect_key,
            arguments=args,
            authorization_decision=decision,
            execute=execute,
            state_snapshot=snapshot,
            effect_observer=observe,
        )
        return result

    def _count(self):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(
                "SELECT count(*) FROM ghostcap_external_effect_outbox"
            ).fetchone()[0]
        finally:
            connection.close()

    def _order(self):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id='tenant-a' AND order_id='ORD-1'"
            ).fetchone()
        finally:
            connection.close()

    def test_outbox_is_committed_in_the_same_transaction_as_local_business_effect(self):
        execution = self._execute_local_effect()
        records = self.outbox.list_records(status="PENDING")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].outbox_id, execution.result["outbox_id"])
        self.assertEqual(records[0].status, "PENDING")
        self.assertEqual(self._order(), (900, "refunded"))

    def test_business_rollback_also_rolls_back_enqueued_provider_effect(self):
        with self.assertRaisesRegex(RuntimeError, "simulate local transaction failure"):
            self._execute_local_effect(fail_after_enqueue=True)
        self.assertEqual(self._count(), 0)
        self.assertEqual(self._order(), (1000, "authorized"))

    def test_same_provider_idempotency_key_and_same_payload_reuses_one_outbox_row(self):
        first = self._execute_local_effect(provider_key="provider-replay-1", effect_key="local-1")
        second = self._execute_local_effect(provider_key="provider-replay-1", effect_key="local-2")
        self.assertEqual(first.result["outbox_id"], second.result["outbox_id"])
        self.assertEqual(self._count(), 1)

    def test_provider_idempotency_key_reuse_for_changed_payload_aborts_local_transaction(self):
        first = self._execute_local_effect(provider_key="provider-conflict-1", effect_key="local-conflict-1")
        before = self._order()
        with self.assertRaises(ExternalEffectOutboxConflict):
            self._execute_local_effect(
                provider_key="provider-conflict-1",
                effect_key="local-conflict-2",
                amount=250,
            )
        self.assertEqual(self._count(), 1)
        self.assertEqual(self._order(), before)
        self.assertEqual(self.outbox.list_records()[0].outbox_id, first.result["outbox_id"])

    def test_provider_success_marks_outbox_succeeded_with_stable_generated_idempotency_key(self):
        execution = self._execute_local_effect()
        provider = FakeProvider()
        worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id="worker-success",
            providers={"test-payments": provider},
        )
        counts = worker.dispatch_batch()
        record = self.outbox.list_records()[0]
        self.assertEqual(counts, {"claimed": 1, "succeeded": 1, "retryable": 0, "ambiguous": 0, "failed": 0})
        self.assertEqual(record.status, "SUCCEEDED")
        self.assertEqual(provider.execute_keys, [execution.result["outbox_id"]])
        self.assertIsNotNone(record.provider_reference)

    def test_ambiguous_provider_outcome_requires_reconciliation_before_any_retry(self):
        execution = self._execute_local_effect()
        provider = FakeProvider()
        provider.execute_outcomes.append(AmbiguousProviderOutcome("request timeout after send"))
        worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id="worker-ambiguous",
            providers={"test-payments": provider},
            reconciliation_delay_seconds=0,
        )
        first = worker.dispatch_batch()
        self.assertEqual(first["ambiguous"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "NEEDS_RECONCILIATION")
        self.assertEqual(provider.execute_keys, [execution.result["outbox_id"]])

        provider.lookup_outcomes.append(ProviderLookupResult(
            "SUCCEEDED",
            provider_reference="provider-ref-reconciled",
            response={"accepted": True, "reconciled": True},
        ))
        reconciled = worker.reconcile_batch()
        self.assertEqual(reconciled["succeeded"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "SUCCEEDED")
        self.assertEqual(provider.execute_keys, [execution.result["outbox_id"]])
        self.assertEqual(provider.lookup_keys, [execution.result["outbox_id"]])

    def test_confirmed_provider_not_found_requeues_with_the_same_idempotency_key(self):
        execution = self._execute_local_effect()
        provider = FakeProvider()
        provider.execute_outcomes.append(AmbiguousProviderOutcome("connection lost"))
        worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id="worker-not-found",
            providers={"test-payments": provider},
            reconciliation_delay_seconds=0,
        )
        worker.dispatch_batch()
        provider.lookup_outcomes.append(ProviderLookupResult("NOT_FOUND"))
        result = worker.reconcile_batch()
        self.assertEqual(result["requeued"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "PENDING")
        second = worker.dispatch_batch()
        self.assertEqual(second["succeeded"], 1)
        self.assertEqual(
            provider.execute_keys,
            [execution.result["outbox_id"], execution.result["outbox_id"]],
        )

    def test_retryable_and_permanent_provider_responses_are_separate_states(self):
        self._execute_local_effect()
        provider = FakeProvider()
        provider.execute_outcomes.extend([
            ProviderRetryableError("confirmed not accepted"),
            ProviderPermanentError("provider rejected request"),
        ])
        worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id="worker-errors",
            providers={"test-payments": provider},
            retry_delay_seconds=0,
        )
        first = worker.dispatch_batch()
        self.assertEqual(first["retryable"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "PENDING")
        second = worker.dispatch_batch()
        self.assertEqual(second["failed"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "FAILED")
        self.assertEqual(len(set(provider.execute_keys)), 1)

    def test_provider_pending_execution_is_not_misreported_as_success(self):
        self._execute_local_effect()
        provider = FakeProvider()
        provider.execute_outcomes.append(ProviderExecutionResult(
            provider_reference="refund-pending",
            response={"status": "pending"},
            status="PENDING",
        ))
        worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id="worker-pending",
            providers={"test-payments": provider},
            reconciliation_delay_seconds=0,
        )
        counts = worker.dispatch_batch()
        self.assertEqual(counts["succeeded"], 0)
        self.assertEqual(counts["ambiguous"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "NEEDS_RECONCILIATION")

    def test_provider_confirmed_failed_lookup_marks_outbox_terminal(self):
        self._execute_local_effect()
        provider = FakeProvider()
        provider.execute_outcomes.append(AmbiguousProviderOutcome("response lost"))
        worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id="worker-failed-lookup",
            providers={"test-payments": provider},
            reconciliation_delay_seconds=0,
        )
        worker.dispatch_batch()
        provider.lookup_outcomes.append(ProviderLookupResult(
            "FAILED",
            provider_reference="refund-failed",
            response={"status": "failed"},
        ))
        result = worker.reconcile_batch()
        self.assertEqual(result["failed"], 1)
        self.assertEqual(self.outbox.list_records()[0].status, "FAILED")

    def test_stale_worker_cannot_complete_a_lease_owned_by_another_worker(self):
        self._execute_local_effect()
        claimed = self.outbox.claim_pending_batch(worker_id="worker-a", lease_seconds=60)
        self.assertEqual(len(claimed), 1)
        with self.assertRaises(ExternalEffectOutboxStateConflict):
            self.outbox.mark_succeeded(
                record=claimed[0],
                worker_id="worker-b",
                provider_reference="provider-ref",
                provider_response={"ok": True},
            )


if __name__ == "__main__":
    unittest.main()
