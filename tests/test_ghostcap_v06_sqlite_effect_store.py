"""Transactional SQLite system-of-record effect-store tests."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.context_attestation import canonical_json
from ghostcap_v06.sqlite_effect_store import (
    SQLiteEffectIdempotencyConflict,
    SQLiteEffectIdentity,
    SQLiteEffectStoreError,
    SQLiteTransactionalEffectStore,
    verify_sqlite_effect_receipt,
)


class SQLiteTransactionalEffectStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="ghostcap-sqlite-effects-")
        self.database_path = os.path.join(self.temp_dir.name, "system-of-record.sqlite3")
        private = Ed25519PrivateKey.generate()
        self.private_pem = private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        self.store = self._store()
        connection = sqlite3.connect(self.database_path)
        try:
            self.store.install_schema(connection)
            connection.execute(
                """
                CREATE TABLE orders (
                    tenant_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    remaining_cents INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, order_id)
                )
                """
            )
            connection.commit()
        finally:
            connection.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _store(self, *, verifier=None, connect_factory=None):
        return SQLiteTransactionalEffectStore(
            dsn=self.database_path,
            database_id="orders-primary",
            issuer_id="sqlite-orders-service",
            key_id="sqlite-orders-key-1",
            private_key_pem=self.private_pem,
            authorization_verifier=verifier or (
                lambda decision: decision.get("decision") == "ALLOW"
                and bool(decision.get("witness_receipt"))
            ),
            connect_factory=connect_factory,
            timeout_seconds=10,
        )

    @staticmethod
    def _identity(*, run_id=None, principal="support-agent-a", tenant="tenant-a"):
        return SQLiteEffectIdentity(
            run_id=run_id or "run-" + uuid.uuid4().hex,
            principal_id=principal,
            tenant_id=tenant,
        )

    @staticmethod
    def _authorization(identity, call_id, tool, arguments):
        return {
            "decision_id": "decision-" + call_id,
            "decision": "ALLOW",
            "run_id": identity.run_id,
            "principal_id": identity.principal_id,
            "tenant_id": identity.tenant_id,
            "call_id": call_id,
            "tool": tool,
            "arguments_sha256": hashlib.sha256(canonical_json(arguments)).hexdigest(),
            "policy_sha256": hashlib.sha256(b"sqlite-effect-test-policy").hexdigest(),
            "witness_receipt": {
                "receipt_id": "witness-" + call_id,
                "signature": "fixture-only-witness-receipt",
            },
        }

    def _insert_order(self, identity, order_id, amount):
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                "INSERT INTO orders (tenant_id, order_id, remaining_cents, status) "
                "VALUES (?, ?, ?, 'authorized')",
                (identity.tenant_id, order_id, amount),
            )
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _snapshot(transaction, identity, _tool, arguments):
        row = transaction.execute(
            "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
            (identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("authoritative order row is missing")
        return {"remaining_cents": row[0], "status": row[1]}

    @staticmethod
    def _execute_refund(transaction, identity, _tool, arguments):
        row = transaction.execute(
            "UPDATE orders SET remaining_cents = remaining_cents - ?, status = 'refunded' "
            "WHERE tenant_id = ? AND order_id = ? AND status = 'authorized' "
            "RETURNING remaining_cents",
            (arguments["amount_cents"], identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("order is not refundable")
        return {
            "order_id": arguments["order_id"],
            "refund_cents": arguments["amount_cents"],
            "remaining_cents": row[0],
        }

    @staticmethod
    def _observe(_transaction, _identity, _tool, arguments, before, after, _result):
        if before is None or after is None:
            raise RuntimeError("authoritative snapshots are required")
        if after["remaining_cents"] != before["remaining_cents"] - arguments["amount_cents"]:
            raise RuntimeError("observed order balance does not match the requested refund")
        return [{
            "path": "orders.remaining_cents",
            "before": before["remaining_cents"],
            "after": after["remaining_cents"],
            "status_after": after["status"],
        }]

    def _execute_once(self, *, identity, call_id, arguments, execute=None, observer=None, store=None):
        return (store or self.store).execute_once(
            identity=identity,
            call_id=call_id,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=self._authorization(identity, call_id, "issue_refund", arguments),
            execute=execute or self._execute_refund,
            state_snapshot=self._snapshot,
            effect_observer=observer or self._observe,
        )

    def test_commits_observed_effect_and_verifies_signed_receipt(self):
        identity = self._identity()
        call_id = "call-" + uuid.uuid4().hex
        order_id = "ORD-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 12000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 2750,
            "idempotency_key": "refund-" + uuid.uuid4().hex,
        }

        result = self._execute_once(identity=identity, call_id=call_id, arguments=arguments)
        self.assertFalse(result.replayed)
        self.assertEqual(result.result["remaining_cents"], 9250)
        self.assertEqual(result.effects[0]["before"], 12000)
        self.assertEqual(result.effects[0]["after"], 9250)

        body = verify_sqlite_effect_receipt(
            result.receipt,
            trusted_effect_issuers={
                "sqlite-orders-service": {
                    "sqlite-orders-key-1": self.store.public_key_pem()
                }
            },
            result=result.result,
            effects=result.effects,
            expected_scope={
                "database_id": "orders-primary",
                "run_id": identity.run_id,
                "principal_id": identity.principal_id,
                "tenant_id": identity.tenant_id,
                "call_id": call_id,
                "tool": "issue_refund",
            },
        )
        self.assertGreaterEqual(body["ledger_id"], 1)
        self.assertTrue(body["sqlite_transaction_id"])
        self.assertEqual(body["database_id"], "orders-primary")

        replay = self._execute_once(
            identity=identity,
            call_id=call_id,
            arguments=arguments,
            execute=lambda *_: self.fail("same-call replay must not execute the mutation"),
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.result, result.result)
        self.assertEqual(replay.receipt, result.receipt)

        connection = sqlite3.connect(self.database_path)
        try:
            state = connection.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()
            count = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(state, (9250, "refunded"))
        self.assertEqual(count, 1)

        with self.assertRaises(ValueError):
            verify_sqlite_effect_receipt(
                result.receipt,
                trusted_effect_issuers={
                    "sqlite-orders-service": {
                        "sqlite-orders-key-1": self.store.public_key_pem()
                    }
                },
                result=result.result,
                effects=[{"path": "orders.remaining_cents", "before": 12000, "after": 1}],
            )

    def test_new_run_and_call_id_replay_same_business_key_without_second_mutation(self):
        identity = self._identity()
        retry_identity = self._identity(principal=identity.principal_id, tenant=identity.tenant_id)
        first_call = "call-first-" + uuid.uuid4().hex
        second_call = "call-retry-" + uuid.uuid4().hex
        order_id = "ORD-RETRY-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 8000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 1250,
            "idempotency_key": "business-refund-" + uuid.uuid4().hex,
        }

        first = self._execute_once(identity=identity, call_id=first_call, arguments=arguments)
        replay = self._execute_once(
            identity=retry_identity,
            call_id=second_call,
            arguments=arguments,
            execute=lambda *_: self.fail("business key must suppress cross-run replay"),
            observer=lambda *_: self.fail("replay must return stored observations"),
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.result, first.result)
        self.assertEqual(replay.receipt, first.receipt)
        self.assertEqual(replay.receipt["body"]["run_id"], identity.run_id)
        self.assertEqual(replay.receipt["body"]["call_id"], first_call)

        connection = sqlite3.connect(self.database_path)
        try:
            balance = connection.execute(
                "SELECT remaining_cents FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(balance, 6750)
        self.assertEqual(rows, 1)

    def test_business_key_rejects_changed_action_and_call_id_rejects_changed_key(self):
        identity = self._identity()
        call_id = "call-conflict-" + uuid.uuid4().hex
        order_id = "ORD-CONFLICT-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 7000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 1000,
            "idempotency_key": "stable-business-key-" + uuid.uuid4().hex,
        }
        self._execute_once(identity=identity, call_id=call_id, arguments=arguments)

        changed = {**arguments, "amount_cents": 2000}
        retry_identity = self._identity(principal=identity.principal_id, tenant=identity.tenant_id)
        with self.assertRaises(SQLiteEffectIdempotencyConflict):
            self._execute_once(identity=retry_identity, call_id="new-call", arguments=changed)

        changed_key = {**arguments, "idempotency_key": "different-key-" + uuid.uuid4().hex}
        with self.assertRaises(SQLiteEffectIdempotencyConflict):
            self._execute_once(identity=identity, call_id=call_id, arguments=changed_key)

    def test_observer_failure_rolls_back_business_mutation_and_ledger(self):
        identity = self._identity()
        call_id = "call-observer-failure-" + uuid.uuid4().hex
        order_id = "ORD-OBSERVER-FAIL-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 5000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 500,
            "idempotency_key": "observer-failure-" + uuid.uuid4().hex,
        }

        with self.assertRaisesRegex(RuntimeError, "observer unavailable"):
            self._execute_once(
                identity=identity,
                call_id=call_id,
                arguments=arguments,
                observer=lambda *_: (_ for _ in ()).throw(RuntimeError("observer unavailable")),
            )
        connection = sqlite3.connect(self.database_path)
        try:
            state = connection.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()
            ledger_count = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency WHERE call_id = ?",
                (call_id,),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(state, (5000, "authorized"))
        self.assertEqual(ledger_count, 0)

        recovered = self._execute_once(identity=identity, call_id=call_id, arguments=arguments)
        self.assertFalse(recovered.replayed)
        self.assertEqual(recovered.result["remaining_cents"], 4500)

    def test_empty_effect_observation_rolls_back_business_mutation(self):
        identity = self._identity()
        call_id = "call-empty-effects-" + uuid.uuid4().hex
        order_id = "ORD-EMPTY-EFFECTS-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 5000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 100,
            "idempotency_key": "empty-effects-" + uuid.uuid4().hex,
        }

        with self.assertRaisesRegex(ValueError, "at least one effect object"):
            self._execute_once(
                identity=identity,
                call_id=call_id,
                arguments=arguments,
                observer=lambda *_: [],
            )
        connection = sqlite3.connect(self.database_path)
        try:
            state = connection.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()
            ledger_count = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency WHERE call_id = ?",
                (call_id,),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(state, (5000, "authorized"))
        self.assertEqual(ledger_count, 0)

    def test_witness_verification_fails_before_database_connection(self):
        identity = self._identity()
        call_id = "call-witness-denied-" + uuid.uuid4().hex
        arguments = {
            "order_id": "ORD-NOT-TOUCHED",
            "amount_cents": 10,
            "idempotency_key": "witness-denied-" + uuid.uuid4().hex,
        }
        rejecting = self._store(
            verifier=lambda _decision: False,
            connect_factory=lambda _dsn: self.fail("database must not open before witness verification"),
        )
        with self.assertRaises(PermissionError):
            self._execute_once(
                identity=identity,
                call_id=call_id,
                arguments=arguments,
                store=rejecting,
            )

    def test_denied_or_empty_witness_decision_never_opens_database(self):
        identity = self._identity()
        call_id = "call-denied-" + uuid.uuid4().hex
        arguments = {
            "order_id": "ORD-NOT-TOUCHED",
            "amount_cents": 10,
            "idempotency_key": "denied-" + uuid.uuid4().hex,
        }
        rejecting = self._store(
            connect_factory=lambda _dsn: self.fail("denied request must not open database")
        )
        denied = self._authorization(identity, call_id, "issue_refund", arguments)
        denied["decision"] = "DENY"
        with self.assertRaises(PermissionError):
            rejecting.execute_once(
                identity=identity,
                call_id=call_id,
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=denied,
                execute=lambda *_: self.fail("denied effect must not execute"),
                state_snapshot=self._snapshot,
                effect_observer=self._observe,
            )
        unwitnessed = self._authorization(identity, "call-no-witness", "issue_refund", arguments)
        unwitnessed["witness_receipt"] = {}
        with self.assertRaises(PermissionError):
            rejecting.execute_once(
                identity=identity,
                call_id="call-no-witness",
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=unwitnessed,
                execute=lambda *_: self.fail("unwitnessed effect must not execute"),
                state_snapshot=self._snapshot,
                effect_observer=self._observe,
            )

    def test_transaction_facade_rejects_transaction_control_and_ddl(self):
        identity = self._identity()
        call_id = "call-unsafe-sql-" + uuid.uuid4().hex
        order_id = "ORD-UNSAFE-SQL-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 2000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 100,
            "idempotency_key": "unsafe-sql-" + uuid.uuid4().hex,
        }
        with self.assertRaisesRegex(ValueError, "one SELECT/INSERT/UPDATE/DELETE/REPLACE"):
            self._execute_once(
                identity=identity,
                call_id=call_id,
                arguments=arguments,
                execute=lambda tx, *_: (tx.execute("COMMIT"), {"should_not": "happen"})[1],
            )
        connection = sqlite3.connect(self.database_path)
        try:
            balance = connection.execute(
                "SELECT remaining_cents FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(balance, 2000)

    def test_concurrent_new_call_ids_with_same_business_key_apply_once(self):
        identity_prefix = "parallel-run-"
        order_id = "ORD-CONCURRENT-" + uuid.uuid4().hex
        base_identity = self._identity()
        self._insert_order(base_identity, order_id, 10000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 400,
            "idempotency_key": "concurrent-refund-" + uuid.uuid4().hex,
        }

        def attempt(index):
            identity = self._identity(
                run_id=identity_prefix + str(index),
                principal=base_identity.principal_id,
                tenant=base_identity.tenant_id,
            )
            call_id = "concurrent-call-" + str(index)
            return self._execute_once(
                identity=identity,
                call_id=call_id,
                arguments=arguments,
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(attempt, range(8)))
        self.assertEqual(sum(not result.replayed for result in results), 1)
        self.assertEqual(len({result.receipt["body"]["ledger_id"] for result in results}), 1)
        connection = sqlite3.connect(self.database_path)
        try:
            balance = connection.execute(
                "SELECT remaining_cents FROM orders WHERE tenant_id = ? AND order_id = ?",
                (base_identity.tenant_id, order_id),
            ).fetchone()[0]
            count = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency WHERE tenant_id = ? AND tool = ? "
                "AND idempotency_key_sha256 = ?",
                (
                    base_identity.tenant_id,
                    "issue_refund",
                    hashlib.sha256(arguments["idempotency_key"].encode("utf-8")).hexdigest(),
                ),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(balance, 9600)
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
