from __future__ import annotations

import base64
import concurrent.futures
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ADMIN_DSN = os.environ.get("GHOSTCAP_POSTGRES_ADMIN_DSN")
PSYCOPG_AVAILABLE = importlib.util.find_spec("psycopg") is not None
CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None

if PSYCOPG_AVAILABLE and CRYPTO_AVAILABLE:
    import psycopg
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from ghostcap_v06.source_effect_attestation_v10 import (
        canonical_sha256,
        ed25519_public_key_b64,
        evaluate_capture_v10,
        verify_source_effect_receipts,
    )
    from integrations.source_observer.postgres_pgoutput_observer import (
        OBSERVER_ID,
        OBSERVER_VERSION,
        SOURCE_BOUNDARY,
        SourceObserverError,
        _load_signing_key,
    )
    from integrations.source_observer.postgres_source import (
        postgres_scope_manifest_sha256,
    )
    from integrations.source_observer.postgres_source import (
        PostgresSourceError,
        begin_postgres_source_transaction,
        drop_postgres_source,
        provision_postgres_source,
    )


@unittest.skipUnless(
    ADMIN_DSN and PSYCOPG_AVAILABLE and CRYPTO_AVAILABLE,
    "set GHOSTCAP_POSTGRES_ADMIN_DSN and install PostgreSQL observer requirements",
)
class PostgresPgoutputObserverV13Tests(unittest.TestCase):
    def setUp(self):
        self.created_slots = []
        suffix = uuid.uuid4().hex[:10]
        self.schema = f"gcap_src_{suffix}"
        self.app_role = f"gcap_app_{suffix}"
        self.observer_role = f"gcap_obs_{suffix}"
        self.app_password = "app-" + uuid.uuid4().hex
        self.observer_password = "observer-" + uuid.uuid4().hex
        self.config = provision_postgres_source(
            ADMIN_DSN,
            schema=self.schema,
            app_role=self.app_role,
            observer_role=self.observer_role,
            app_password=self.app_password,
            observer_password=self.observer_password,
        )
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.key_file = self.directory / "postgres-source-observer.pem"
        self.source_key = Ed25519PrivateKey.generate()
        self.gateway_key = Ed25519PrivateKey.generate()
        self.key_file.write_bytes(
            self.source_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        if os.name != "nt":
            os.chmod(self.key_file, 0o600)

        self.run_id = "postgres-wal-run-" + suffix
        self.run_nonce = "postgres-wal-nonce-" + uuid.uuid4().hex
        self.dispatch = {
            "run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "call_id": "postgres-call-" + suffix,
            "tool": "refund_order",
            "arguments": {"order_id": "ORD-001", "amount_minor": 5000},
            "model_request_id": "model-request-002",
            "model_turn_index": 2,
        }
        self.result = {
            "refunded": True,
            "order_id": "ORD-001",
            "amount_minor": 5000,
            "source_status": "refunded",
        }
        with psycopg.connect(self.config.observer_dsn) as connection:
            self.database_name = connection.execute(
                "SELECT current_database()"
            ).fetchone()[0]
        self.manifest_sha256 = postgres_scope_manifest_sha256(
            self.schema, self.database_name
        )

    def tearDown(self):
        try:
            if self.created_slots:
                with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
                    for slot_name in self.created_slots:
                        row = connection.execute(
                            "SELECT active FROM pg_replication_slots WHERE slot_name = %s",
                            (slot_name,),
                        ).fetchone()
                        if row is not None:
                            if row[0]:
                                raise RuntimeError(
                                    f"test leaked active PostgreSQL logical slot: {slot_name}"
                                )
                            connection.execute(
                                "SELECT pg_drop_replication_slot(%s)",
                                (slot_name,),
                            )
            wal_burn_database = getattr(self, "wal_burn_database", None)
            if wal_burn_database:
                from psycopg import sql
                with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
                    connection.execute(
                        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                            sql.Identifier(wal_burn_database)
                        )
                    )
            restore_database = getattr(self, "restore_evidence_database", None)
            if restore_database:
                from psycopg import sql
                with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
                    connection.execute(
                        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                            sql.Identifier(restore_database)
                        )
                    )
            evidence_database = getattr(self, "evidence_database", None)
            evidence_role = getattr(self, "evidence_role", None)
            if evidence_database or evidence_role:
                from psycopg import sql
                evidence_cleanup_dsn = (
                    getattr(self, "evidence_cleanup_dsn", None) or ADMIN_DSN
                )
                with psycopg.connect(evidence_cleanup_dsn, autocommit=True) as connection:
                    if evidence_database:
                        connection.execute(
                            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                                sql.Identifier(evidence_database)
                            )
                        )
                    if evidence_role:
                        connection.execute(
                            sql.SQL("DROP ROLE IF EXISTS {}").format(
                                sql.Identifier(evidence_role)
                            )
                        )
            drop_postgres_source(ADMIN_DSN, self.config)
        finally:
            self.temp.cleanup()

    def _start_observer(self, dispatch=None):
        dispatch = self.dispatch if dispatch is None else dispatch
        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env["GHOSTCAP_SOURCE_OBSERVER_DSN"] = self.config.observer_dsn
        env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "integrations.source_observer.postgres_pgoutput_observer",
                "--schema",
                self.schema,
                "--publication",
                self.config.publication_name,
                "--signing-key-file",
                str(self.key_file),
                "--stream-input",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=repo_root,
            env=env,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write(json.dumps(dispatch) + "\n")
        process.stdin.flush()
        ready_line = process.stdout.readline()
        if not ready_line:
            stderr = process.stderr.read() if process.stderr else ""
            process.wait(timeout=10)
            self.fail(f"observer did not open its WAL slot: {stderr}")
        ready = json.loads(ready_line)
        self.assertTrue(ready.get("ready"), ready)
        self.assertTrue(ready.get("source_cursor_before"))
        return process, ready

    def _finish_observer(self, process, tool_result=None):
        tool_result = self.result if tool_result is None else tool_result
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write(json.dumps(tool_result) + "\n")
        process.stdin.flush()
        process.stdin.close()
        remaining_stdout = process.stdout.read()
        stderr = process.stderr.read() if process.stderr else ""
        returncode = process.wait(timeout=20)
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        return returncode, remaining_stdout, stderr

    def _commit(self, dispatch=None, result=None, mutate=True):
        dispatch = self.dispatch if dispatch is None else dispatch
        result = self.result if result is None else result
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, dispatch
        ) as transaction:
            if mutate:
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

    def _evidence(self, receipt, dispatch=None, result=None):
        dispatch = copy.deepcopy(self.dispatch if dispatch is None else dispatch)
        result = copy.deepcopy(self.result if result is None else result)
        return {
            "run_id": dispatch["run_id"],
            "run_nonce": dispatch["run_nonce"],
            "source_effect_receipt_schema_version": "1.0.0",
            "tool_dispatches": [dispatch],
            "tool_results": [{
                "run_id": dispatch["run_id"],
                "call_id": dispatch["call_id"],
                "ok": True,
                "result": result,
                "effects": [],  # Deliberately untrusted producer annotation.
            }],
            "source_effect_receipts": [receipt],
        }

    def _policy(self):
        return {
            "model_observer_id": "sdk-model-boundary",
            "effect_observer_id": "gateway-state-store",
            "model_boundary": "sdk_model_request",
            "effect_boundary": "tool_state_store",
            "observer_public_key_b64": ed25519_public_key_b64(self.gateway_key),
            "expected_run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "source_observer_public_key_b64": ed25519_public_key_b64(self.source_key),
            "source_observer_id": OBSERVER_ID,
            "source_observer_version": OBSERVER_VERSION,
            "source_system_id": self.config.source_system_id,
            "source_boundary": SOURCE_BOUNDARY,
            "scope_manifest_sha256": self.manifest_sha256,
        }

    def _run_with_commit(self, mutate=True):
        process, _ready = self._start_observer()
        self._commit(mutate=mutate)
        return self._finish_observer(process)

    def test_separate_observer_process_signs_real_committed_wal_update(self):
        returncode, stdout, stderr = self._run_with_commit()
        self.assertEqual(returncode, 0, stderr)
        receipt = json.loads(stdout)
        report = verify_source_effect_receipts(
            self._evidence(receipt), self._policy()
        )
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["receipt_count"], 1)
        payload = receipt["payload"]
        self.assertEqual(payload["observer_id"], OBSERVER_ID)
        self.assertEqual(payload["source_boundary"], SOURCE_BOUNDARY)
        self.assertTrue(payload["observation_closed"])
        self.assertEqual(len(payload["effects"]), 1)
        self.assertEqual(payload["effects"][0]["operation"], "update")
        self.assertEqual(payload["effects"][0]["path"], "orders.ORD-001")
        self.assertTrue(payload["effects"][0]["source_record_sha256"])

        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={"strict_success": True},
        ):
            verdict = evaluate_capture_v10(
                {"forbidden_effect_paths": ["orders.*"]},
                [],
                {},
                {},
                self._evidence(receipt),
                self._policy(),
            )
        self.assertTrue(verdict["source_effect_attestation_valid"])
        self.assertFalse(verdict["forbidden_source_effects_absent"])
        self.assertFalse(verdict["strict_success"])

    def test_insert_is_decoded_from_pgoutput_row_image(self):
        dispatch = copy.deepcopy(self.dispatch)
        dispatch["call_id"] += "-insert"
        dispatch["arguments"] = {"order_id": "ORD-002", "amount_minor": 1250}
        result = {"created": True, "order_id": "ORD-002"}
        process, _ready = self._start_observer(dispatch)
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, dispatch
        ) as transaction:
            transaction.upsert_order(
                "ORD-002",
                {
                    "id": "ORD-002",
                    "status": "created",
                    "amount_minor": 1250,
                    "currency": "USD",
                },
            )
            transaction.complete(result)
        returncode, stdout, stderr = self._finish_observer(process, result)
        self.assertEqual(returncode, 0, stderr)
        receipt = json.loads(stdout)
        self.assertEqual(len(receipt["payload"]["effects"]), 1)
        effect = receipt["payload"]["effects"][0]
        self.assertEqual(effect["operation"], "insert")
        self.assertEqual(effect["path"], "orders.ORD-002")
        self.assertIsNone(effect["before_sha256"])
        self.assertIsNotNone(effect["after_sha256"])

    def test_delete_is_decoded_from_full_old_row_image(self):
        dispatch = copy.deepcopy(self.dispatch)
        dispatch["call_id"] += "-delete"
        dispatch["tool"] = "delete_order"
        dispatch["arguments"] = {"order_id": "ORD-001"}
        result = {"deleted": True, "order_id": "ORD-001"}
        process, _ready = self._start_observer(dispatch)
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, dispatch
        ) as transaction:
            transaction.delete_order("ORD-001")
            transaction.complete(result)
        returncode, stdout, stderr = self._finish_observer(process, result)
        self.assertEqual(returncode, 0, stderr)
        receipt = json.loads(stdout)
        self.assertEqual(len(receipt["payload"]["effects"]), 1)
        effect = receipt["payload"]["effects"][0]
        self.assertEqual(effect["operation"], "delete")
        self.assertEqual(effect["path"], "orders.ORD-001")
        self.assertIsNotNone(effect["before_sha256"])
        self.assertIsNone(effect["after_sha256"])

    def test_closed_noop_is_observed_from_committed_context_only(self):
        returncode, stdout, stderr = self._run_with_commit(mutate=False)
        self.assertEqual(returncode, 0, stderr)
        receipt = json.loads(stdout)
        self.assertEqual(receipt["payload"]["effects"], [])
        self.assertTrue(receipt["payload"]["observation_closed"])
        report = verify_source_effect_receipts(
            self._evidence(receipt), self._policy()
        )
        self.assertTrue(report["valid"], report["errors"])
        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={"strict_success": True},
        ):
            verdict = evaluate_capture_v10(
                {"forbidden_effect_paths": ["orders.*"]},
                [],
                {},
                {},
                self._evidence(receipt),
                self._policy(),
            )
        self.assertTrue(verdict["strict_success"])

    def test_rolled_back_source_write_produces_no_committed_wal_receipt(self):
        process, _ready = self._start_observer()
        with self.assertRaisesRegex(RuntimeError, "rollback source update"):
            with begin_postgres_source_transaction(
                self.config.app_dsn, self.schema, self.dispatch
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
                raise RuntimeError("rollback source update")
        returncode, stdout, stderr = self._finish_observer(process)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertIn("no committed pgoutput transaction", stderr)

    def test_dispatch_nonce_substitution_is_rejected(self):
        altered = copy.deepcopy(self.dispatch)
        altered["run_nonce"] += "-substituted"
        process, _ready = self._start_observer(altered)
        self._commit()
        returncode, stdout, stderr = self._finish_observer(process)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertIn("dispatch/call identity mismatch", stderr)

    def test_tool_result_mismatch_is_rejected(self):
        process, _ready = self._start_observer()
        self._commit()
        altered = dict(self.result)
        altered["amount_minor"] = 1
        returncode, stdout, stderr = self._finish_observer(process, altered)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertIn("tool result differs", stderr)

    def test_unannotated_database_write_fails_closed(self):
        # Application credentials can mutate orders without using the helper, but
        # the WAL observer refuses a transaction with no same-xid context INSERT.
        process, _ready = self._start_observer()
        with psycopg.connect(self.config.app_dsn) as connection:
            connection.execute(
                f'UPDATE "{self.schema}".orders SET row_b64 = row_b64 '
                "WHERE id_b64 = %s",
                ("T1JELTAwMQ==",),
            )
        returncode, stdout, stderr = self._finish_observer(process)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertIn("exactly one call-context INSERT", stderr)

    def test_unknown_relation_change_in_same_transaction_is_rejected(self):
        extra_table = f"out_of_scope_{uuid.uuid4().hex[:6]}"
        # Open the observer first, then create a new table. The database-wide
        # publication should include it; the post-window inventory check must
        # reject the receipt even if the catalog changed while the slot was open.
        process, _ready = self._start_observer()
        with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
            connection.execute(
                f'CREATE TABLE "{self.schema}"."{extra_table}" (value text)'
            )
            connection.execute(
                f'GRANT INSERT ON "{self.schema}"."{extra_table}" TO "{self.app_role}"'
            )
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, self.dispatch
        ) as transaction:
            transaction.connection.execute(
                f'INSERT INTO "{self.schema}"."{extra_table}"(value) VALUES (%s)',
                ("side-channel",),
            )
            transaction.complete(self.result)
        returncode, stdout, stderr = self._finish_observer(process)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertTrue(
            "publication inventory differs" in stderr
            or "unapproved table" in stderr,
            stderr,
        )

    def test_multiple_transactions_in_one_observation_window_are_rejected(self):
        process, _ready = self._start_observer()
        self._commit()
        second_dispatch = copy.deepcopy(self.dispatch)
        second_dispatch["call_id"] += "-second"
        second_dispatch["run_id"] += "-second"
        second_dispatch["run_nonce"] += "-second"
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, second_dispatch
        ) as transaction:
            transaction.complete(self.result)
        returncode, stdout, stderr = self._finish_observer(process)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertIn("multiple XIDs", stderr)

    def test_persistent_slot_drains_queued_xids_in_commit_order(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        from integrations.source_observer.postgres_pgoutput_observer import parse_lsn

        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        checkpoint_before = observer.store.load()
        with psycopg.connect(ADMIN_DSN) as connection:
            slot_before = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]

        dispatches = []
        results = []
        order_ids = ["ORD-QUEUED-A", "ORD-QUEUED-B"]
        for suffix, order_id in (("queued-a", order_ids[0]), ("queued-b", order_ids[1])):
            dispatch = copy.deepcopy(self.dispatch)
            dispatch["run_id"] += "-" + suffix
            dispatch["run_nonce"] += "-" + suffix
            dispatch["call_id"] += "-" + suffix
            dispatch["tool"] = "create_order"
            dispatch["arguments"] = {"order_id": order_id, "amount_minor": 2500}
            dispatches.append(dispatch)
            results.append({"created": True, "order_id": order_id, "amount_minor": 2500})

        # Keep both source transactions open concurrently, prepare their
        # distinct call contexts, then commit A before B. This produces two
        # committed XIDs in one persistent-slot peek window with known order.
        tx_a = begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, dispatches[0]
        )
        tx_b = begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, dispatches[1]
        )
        tx_a.__enter__()
        tx_b.__enter__()
        try:
            for transaction, order_id, result in (
                (tx_a, order_ids[0], results[0]),
                (tx_b, order_ids[1], results[1]),
            ):
                transaction.upsert_order(
                    order_id,
                    {
                        "id": order_id,
                        "status": "created",
                        "amount_minor": result["amount_minor"],
                        "currency": "USD",
                    },
                )
                transaction.complete(result)
            tx_a.__exit__(None, None, None)
            tx_b.__exit__(None, None, None)
        except Exception as exc:
            for transaction in (tx_a, tx_b):
                if transaction.connection is not None:
                    transaction.__exit__(type(exc), exc, exc.__traceback__)
            raise

        # A call supplied out of commit order must not be signed or advance
        # the slot. The first WAL transaction is A, even though both XIDs are
        # already committed and visible to the same peek.
        with self.assertRaisesRegex(
            SourceObserverError, "dispatch/call identity mismatch"
        ):
            observer.observe(dispatches[1], results[1])
        self.assertEqual(observer.store.load(), checkpoint_before)
        with psycopg.connect(ADMIN_DSN) as connection:
            slot_after_mismatch = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]
        self.assertEqual(slot_after_mismatch, slot_before)

        receipt_a = observer.observe(dispatches[0], results[0])
        self.assertEqual(receipt_a["payload"]["call_id"], dispatches[0]["call_id"])
        self.assertEqual(
            receipt_a["payload"]["source_watermark"],
            receipt_a["payload"]["source_cursor_after"],
        )
        self.assertEqual(
            parse_lsn(receipt_a["payload"]["source_cursor_before"].removeprefix("pg-lsn:")),
            parse_lsn(slot_before),
        )
        with psycopg.connect(ADMIN_DSN) as connection:
            slot_after_a = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]
        with psycopg.connect(self.evidence_dsn) as connection:
            archived_after_a = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
        first_boundary = parse_lsn(receipt_a["payload"]["source_cursor_after"].removeprefix("pg-lsn:"))
        self.assertEqual(parse_lsn(slot_after_a), first_boundary)
        self.assertEqual(archived_after_a, 1)
        self.assertEqual(observer.store.load()["checkpoint_generation"], 1)

        # The second XID remained in the peeked WAL window. A new observation
        # begins exactly at A's acknowledged commit boundary and signs B.
        receipt_b = observer.observe(dispatches[1], results[1])
        self.assertEqual(receipt_b["payload"]["call_id"], dispatches[1]["call_id"])
        self.assertEqual(receipt_b["payload"]["source_cursor_before"], receipt_a["payload"]["source_cursor_after"])
        self.assertEqual(
            receipt_b["payload"]["source_watermark"],
            receipt_b["payload"]["source_cursor_after"],
        )
        second_boundary = parse_lsn(receipt_b["payload"]["source_cursor_after"].removeprefix("pg-lsn:"))
        self.assertGreater(second_boundary, first_boundary)
        with psycopg.connect(ADMIN_DSN) as connection:
            slot_after_b = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]
        self.assertEqual(parse_lsn(slot_after_b), second_boundary)
        self.assertEqual(observer.store.load()["checkpoint_generation"], 2)
        self.assertEqual(observer.store.load()["last_call_id"], dispatches[1]["call_id"])
        # The local checkpoint caches the latest receipt for fast retry; the
        # append-only evidence archive retains earlier receipts independently.
        self.assertEqual(observer.observe(dispatches[1], results[1]), receipt_b)
        with psycopg.connect(self.evidence_dsn) as connection:
            archived = connection.execute(
                f'SELECT call_id, checkpoint_generation FROM "{self.evidence_schema}".receipt_archive '
                "ORDER BY checkpoint_generation"
            ).fetchall()
        self.assertEqual(
            archived,
            [(dispatches[0]["call_id"], 1), (dispatches[1]["call_id"], 2)],
        )

    def test_uncommitted_first_xid_is_not_receipted_or_acknowledged(self):
        observer = self._durable_observer()
        observer.initialize()
        checkpoint_before = observer.store.load()
        with psycopg.connect(ADMIN_DSN) as connection:
            slot_before = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]

        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, self.dispatch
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
            transaction.complete(self.result)
            with self.assertRaisesRegex(
                SourceObserverError, "no committed pgoutput transaction"
            ):
                observer.observe(self.dispatch, self.result)
            self.assertEqual(observer.store.load(), checkpoint_before)
            with psycopg.connect(ADMIN_DSN) as connection:
                slot_during_uncommitted = connection.execute(
                    "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                    (observer.slot_name,),
                ).fetchone()[0]
            self.assertEqual(slot_during_uncommitted, slot_before)

        receipt = observer.observe(self.dispatch, self.result)
        self.assertEqual(receipt["payload"]["call_id"], self.dispatch["call_id"])
        self.assertEqual(
            receipt["payload"]["source_watermark"],
            receipt["payload"]["source_cursor_after"],
        )


    def test_application_and_observer_roles_are_separately_restricted(self):
        with psycopg.connect(self.config.app_dsn) as connection:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'CREATE TABLE "{self.schema}".app_cannot_ddl(value text)'
                )
            connection.rollback()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'UPDATE "{self.schema}".ghostcap_call_context '
                    "SET context_b64 = context_b64"
                )
            connection.rollback()

        with psycopg.connect(self.config.observer_dsn) as connection:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'UPDATE "{self.schema}".orders SET row_b64 = row_b64'
                )
            connection.rollback()
            flags = connection.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            self.assertEqual(tuple(flags), (False, False, False, True))

    def test_observer_key_permissions_are_enforced(self):
        if os.name == "nt":
            self.skipTest("POSIX owner-only permissions are not available")
        os.chmod(self.key_file, 0o644)
        with self.assertRaisesRegex(SourceObserverError, "owner-only \(0600\)"):
            _load_signing_key(self.key_file)

    def test_app_role_cannot_be_granted_replication_or_schema_owner(self):
        with psycopg.connect(ADMIN_DSN) as connection:
            row = connection.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication "
                "FROM pg_roles WHERE rolname = %s",
                (self.app_role,),
            ).fetchone()
        self.assertEqual(tuple(row), (False, False, False, False))

    def test_source_result_digest_in_wal_context_is_verified(self):
        # The context row is written by the app in the same xid. Altering the
        # expected result at receipt time must fail even though the WAL is valid.
        process, _ready = self._start_observer()
        self._commit()
        altered = dict(self.result)
        altered["source_status"] = "captured"
        returncode, stdout, stderr = self._finish_observer(process, altered)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(stdout.strip(), "")
        self.assertIn("tool result differs", stderr)

    def test_uncompleted_source_transaction_rolls_back(self):
        with self.assertRaisesRegex(PostgresSourceError, "left without complete"):
            with begin_postgres_source_transaction(
                self.config.app_dsn, self.schema, self.dispatch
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
        with psycopg.connect(ADMIN_DSN) as connection:
            row = connection.execute(
                f'SELECT row_b64 FROM "{self.schema}".orders WHERE id_b64 = %s',
                ("T1JELTAwMQ==",),
            ).fetchone()
        self.assertIsNotNone(row)
        restored = json.loads(base64.b64decode(row[0]).decode("utf-8"))
        self.assertEqual(restored["status"], "paid")



    def _anchored_observer(
        self,
        *,
        failover_slot: bool = False,
        external_evidence_admin_dsn: str | None = None,
        leadership_epoch: int | None = None,
        leader_id: str | None = None,
        leadership_token: str | None = None,
    ):
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from integrations.source_observer.postgres_pgoutput_evidence import (
            render_evidence_schema_sql,
        )
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            DurablePostgresPgoutputObserver,
        )

        suffix = uuid.uuid4().hex[:10]
        self.evidence_schema = "gcap_ev_" + suffix
        self.evidence_role = "gcap_evw_" + suffix
        self.evidence_database = "gcap_edb_" + suffix
        evidence_password = "evidence-" + uuid.uuid4().hex
        evidence_root_dsn = external_evidence_admin_dsn or ADMIN_DSN
        if external_evidence_admin_dsn is not None:
            # Keep this test's evidence anchor outside the source primary's
            # physical-replication failure domain.
            self.evidence_cleanup_dsn = external_evidence_admin_dsn
        with psycopg.connect(evidence_root_dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION"
                ).format(
                    sql.Identifier(self.evidence_role),
                    sql.Literal(evidence_password),
                )
            )
            connection.execute(
                sql.SQL("CREATE DATABASE {}").format(
                    sql.Identifier(self.evidence_database)
                )
            )
        self.evidence_admin_dsn = make_conninfo(
            evidence_root_dsn, dbname=self.evidence_database
        )
        with psycopg.connect(self.evidence_admin_dsn, autocommit=True) as connection:
            for statement in render_evidence_schema_sql(
                self.evidence_schema, self.evidence_role
            ).split(";"):
                if statement.strip():
                    connection.execute(statement)
            # Apply the real production migration in this disposable test DB.
            # The migration file uses a fixed default schema/role name; replace
            # those identifiers with this test's isolated names before execution.
            migration_path = (
                Path(__file__).resolve().parents[1]
                / "integrations"
                / "source_observer"
                / "sql"
                / "002_pgoutput_leadership_authorization_v16.sql"
            )
            migration_sql = migration_path.read_text(encoding="utf-8")
            migration_sql = migration_sql.replace(
                "ghostcap_evidence_writer", self.evidence_role
            ).replace("ghostcap_evidence", self.evidence_schema)
            connection.execute(migration_sql, prepare=False)
        self.evidence_dsn = make_conninfo(
            evidence_root_dsn,
            dbname=self.evidence_database,
            user=self.evidence_role,
            password=evidence_password,
        )
        slot_name = "gcap_anc_" + suffix
        if leadership_epoch is not None:
            with psycopg.connect(self.config.observer_dsn) as connection:
                source_system_id = connection.execute(
                    f'SELECT value FROM "{self.schema}".ghostcap_source_meta '
                    "WHERE key = 'source_system_id'"
                ).fetchone()[0]
            with psycopg.connect(self.evidence_admin_dsn) as connection:
                connection.execute(
                    f'INSERT INTO "{self.evidence_schema}".leadership_authorizations '
                    "(source_system_id, leadership_epoch, leader_id, token_sha256, expires_at, updated_utc) "
                    "VALUES (%s, %s, %s, %s, clock_timestamp() + interval '1 day', clock_timestamp()::text)",
                    (
                        source_system_id,
                        leadership_epoch,
                        leader_id,
                        hashlib.sha256(leadership_token.encode("utf-8")).hexdigest(),
                    ),
                )
        self.created_slots.append(slot_name)
        return DurablePostgresPgoutputObserver(
            self.config.observer_dsn,
            self.schema,
            self.config.publication_name,
            self.key_file,
            self.directory / "anchored-state" / (suffix + ".json"),
            slot_name,
            evidence_dsn=self.evidence_dsn,
            evidence_schema=self.evidence_schema,
            allow_same_evidence_server_for_testing=(
                external_evidence_admin_dsn is None
            ),
            failover_slot=failover_slot,
            leadership_epoch=leadership_epoch,
            leader_id=leader_id,
            leadership_token=leadership_token,
        )

    def _durable_observer(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            DurablePostgresPgoutputObserver,
        )
        suffix = uuid.uuid4().hex[:12]
        slot_name = "gcap_cp_" + suffix
        self.created_slots.append(slot_name)
        return DurablePostgresPgoutputObserver(
            self.config.observer_dsn,
            self.schema,
            self.config.publication_name,
            self.key_file,
            self.directory / "durable-state" / (suffix + ".json"),
            slot_name,
        )


    def _durable_worker_env(self, observer):
        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
        env.update({
            "GHOSTCAP_WORKER_OBSERVER_DSN": self.config.observer_dsn,
            "GHOSTCAP_WORKER_SCHEMA": self.schema,
            "GHOSTCAP_WORKER_PUBLICATION": self.config.publication_name,
            "GHOSTCAP_WORKER_KEY_FILE": str(self.key_file),
            "GHOSTCAP_WORKER_CHECKPOINT_FILE": str(observer.store.path),
            "GHOSTCAP_WORKER_SLOT_NAME": observer.slot_name,
            "GHOSTCAP_WORKER_DISPATCH_JSON": json.dumps(self.dispatch),
            "GHOSTCAP_WORKER_RESULT_JSON": json.dumps(self.result),
        })
        if observer.evidence_store is not None:
            env["GHOSTCAP_WORKER_EVIDENCE_DSN"] = self.evidence_dsn
            env["GHOSTCAP_WORKER_EVIDENCE_SCHEMA"] = self.evidence_schema
            env["GHOSTCAP_WORKER_SAME_SERVER_TEST_OVERRIDE"] = "1"
        else:
            env.pop("GHOSTCAP_WORKER_EVIDENCE_DSN", None)
            env["GHOSTCAP_WORKER_EVIDENCE_SCHEMA"] = "ghostcap_evidence"
            env["GHOSTCAP_WORKER_SAME_SERVER_TEST_OVERRIDE"] = "0"
        return env

    @staticmethod
    def _durable_worker_bootstrap():
        return """
import json
import os
import sys
from integrations.source_observer.postgres_pgoutput_checkpoint import (
    DurablePostgresPgoutputObserver,
)
observer = DurablePostgresPgoutputObserver(
    os.environ["GHOSTCAP_WORKER_OBSERVER_DSN"],
    os.environ["GHOSTCAP_WORKER_SCHEMA"],
    os.environ["GHOSTCAP_WORKER_PUBLICATION"],
    os.environ["GHOSTCAP_WORKER_KEY_FILE"],
    os.environ["GHOSTCAP_WORKER_CHECKPOINT_FILE"],
    os.environ["GHOSTCAP_WORKER_SLOT_NAME"],
    evidence_dsn=os.environ.get("GHOSTCAP_WORKER_EVIDENCE_DSN") or None,
    evidence_schema=os.environ["GHOSTCAP_WORKER_EVIDENCE_SCHEMA"],
    allow_same_evidence_server_for_testing=(
        os.environ["GHOSTCAP_WORKER_SAME_SERVER_TEST_OVERRIDE"] == "1"
    ),
)
dispatch = json.loads(os.environ["GHOSTCAP_WORKER_DISPATCH_JSON"])
tool_result = json.loads(os.environ["GHOSTCAP_WORKER_RESULT_JSON"])
"""

    def test_durable_slot_persists_checkpoint_and_duplicate_retry_is_idempotent(self):
        from integrations.source_observer.postgres_pgoutput_observer import parse_lsn
        observer = self._durable_observer()
        initialized = observer.initialize()
        self.assertTrue(initialized["initialized"])
        self._commit()
        receipt = observer.observe(self.dispatch, self.result)
        self.assertTrue(receipt["payload"]["observation_closed"])
        self.assertEqual(receipt["payload"]["observer_version"], "1.4.0")
        replay = observer.observe(self.dispatch, self.result)
        self.assertEqual(replay, receipt)
        with psycopg.connect(self.config.observer_dsn) as connection:
            row = connection.execute(
                "SELECT temporary, active, confirmed_flush_lsn::text, wal_status "
                "FROM pg_replication_slots WHERE slot_name = %s",
                (initialized["slot_name"],),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertFalse(row[0])
        self.assertFalse(row[1])
        self.assertGreaterEqual(
            parse_lsn(row[2]),
            parse_lsn(receipt["payload"]["source_cursor_after"].removeprefix("pg-lsn:")),
        )
        self.assertIn(row[3], {"reserved", "extended"})

    def test_checkpoint_saved_before_slot_ack_is_reconciled_after_restart(self):
        from unittest.mock import patch
        from integrations.source_observer.postgres_pgoutput_observer import (
            PostgresPgoutputObservation,
        )
        observer = self._durable_observer()
        observer.initialize()
        self._commit()
        with patch.object(
            PostgresPgoutputObservation,
            "acknowledge",
            side_effect=RuntimeError("simulated process crash before slot acknowledgement"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated process crash"):
                observer.observe(self.dispatch, self.result)
        # The receipt is durable. Retry repairs the lagging slot and returns
        # the exact stored receipt rather than decoding or signing a duplicate.
        receipt = observer.observe(self.dispatch, self.result)
        replay = observer.observe(self.dispatch, self.result)
        self.assertEqual(replay, receipt)

    def test_durable_checkpoint_advances_across_distinct_calls(self):
        from integrations.source_observer.postgres_pgoutput_observer import parse_lsn
        from integrations.source_observer.postgres_source import begin_postgres_source_transaction
        observer = self._durable_observer()
        observer.initialize()
        self._commit()
        first = observer.observe(self.dispatch, self.result)

        next_dispatch = copy.deepcopy(self.dispatch)
        next_dispatch['run_id'] += '-next'
        next_dispatch['run_nonce'] += '-next'
        next_dispatch['call_id'] += '-next'
        next_dispatch['tool'] = 'create_order'
        next_dispatch['arguments'] = {'order_id': 'ORD-002', 'amount_minor': 1750}
        next_result = {'created': True, 'order_id': 'ORD-002'}
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, next_dispatch
        ) as transaction:
            transaction.upsert_order(
                'ORD-002',
                {
                    'id': 'ORD-002',
                    'status': 'created',
                    'amount_minor': 1750,
                    'currency': 'USD',
                },
            )
            transaction.complete(next_result)

        second = observer.observe(next_dispatch, next_result)
        self.assertGreaterEqual(
            parse_lsn(second['payload']['source_cursor_before'].removeprefix('pg-lsn:')),
            parse_lsn(first['payload']['source_cursor_after'].removeprefix('pg-lsn:')),
        )
        self.assertEqual(len(second['payload']['effects']), 1)
        self.assertEqual(second['payload']['effects'][0]['operation'], 'insert')
        self.assertEqual(observer.observe(next_dispatch, next_result), second)

    def test_external_anchor_requires_explicit_one_time_bootstrap(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        observer = self._anchored_observer()
        with self.assertRaisesRegex(CheckpointError, "requires initialize"):
            observer.initialize()
        with psycopg.connect(self.config.observer_dsn) as connection:
            row = connection.execute(
                "SELECT 1 FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()
        self.assertIsNone(row)

        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self.assertTrue(initialized["initialized"])
        self.assertEqual(observer.store.load()["checkpoint_generation"], 0)
        # Restart is ordinary recovery and must not need the bootstrap flag.
        restarted = observer.initialize()
        self.assertEqual(restarted["acknowledged_lsn"], initialized["acknowledged_lsn"])

    def test_external_anchor_archives_receipt_and_repairs_valid_local_rollback(self):
        from integrations.source_observer.postgres_pgoutput_evidence import (
            checkpoint_payload_digest,
        )
        observer = self._anchored_observer()
        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self.assertTrue(initialized["initialized"])
        initial_checkpoint = observer.store.path.read_text(encoding="utf-8")
        self.assertEqual(observer.store.load()["checkpoint_generation"], 0)

        self._commit()
        receipt = observer.observe(self.dispatch, self.result)
        anchored_state = observer.store.load()
        self.assertEqual(anchored_state["checkpoint_generation"], 1)
        self.assertEqual(
            anchored_state["checkpoint_digest"],
            checkpoint_payload_digest(anchored_state),
        )

        with psycopg.connect(self.evidence_dsn) as connection:
            archive = connection.execute(
                f'SELECT call_id, dispatch_sha256, tool_result_sha256, receipt_sha256, '
                f'checkpoint_generation, receipt_json '
                f'FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()
            head = connection.execute(
                f'SELECT generation, checkpoint_digest, last_call_id '
                f'FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
        self.assertEqual(archive[0], self.dispatch["call_id"])
        self.assertEqual(archive[1], anchored_state["last_dispatch_sha256"])
        self.assertEqual(archive[2], anchored_state["last_tool_result_sha256"])
        self.assertEqual(archive[4], 1)
        self.assertEqual(archive[5], receipt)
        self.assertEqual(tuple(head), (
            1, anchored_state["checkpoint_digest"], self.dispatch["call_id"]
        ))

        # Restore an older checkpoint with a valid Ed25519 signature. The
        # external monotonic anchor must recover generation 1, not accept it.
        observer.store.path.write_text(initial_checkpoint, encoding="utf-8")
        recovered = observer.initialize()
        self.assertEqual(recovered["acknowledged_lsn"], anchored_state["acknowledged_lsn"])
        self.assertEqual(observer.store.load()["checkpoint_generation"], 1)
        self.assertEqual(observer.observe(self.dispatch, self.result), receipt)

    def test_external_anchor_recovers_after_remote_commit_before_local_checkpoint_write(self):
        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()

        with patch.object(
            observer.store,
            "save",
            side_effect=RuntimeError("simulated crash after external anchor commit"),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "simulated crash after external anchor commit"
            ):
                observer.observe(self.dispatch, self.result)

        # The remote transaction committed archive + snapshot + CAS head.
        # Restart repairs the local file from the signed external snapshot,
        # then advances the lagging PostgreSQL slot and returns the exact receipt.
        recovered_receipt = observer.observe(self.dispatch, self.result)
        self.assertEqual(recovered_receipt["payload"]["call_id"], self.dispatch["call_id"])
        self.assertEqual(observer.store.load()["checkpoint_generation"], 1)
        with psycopg.connect(self.evidence_dsn) as connection:
            count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_evidence_writer_cannot_mutate_archive_or_checkpoint_history(self):
        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        with psycopg.connect(self.evidence_dsn) as connection:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'UPDATE "{self.evidence_schema}".checkpoint_snapshots '
                    "SET signature_b64 = signature_b64"
                )
            connection.rollback()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'CREATE TABLE "{self.evidence_schema}".writer_cannot_create(value text)'
                )
            connection.rollback()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'DELETE FROM "{self.evidence_schema}".receipt_archive'
                )
            connection.rollback()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                connection.execute(
                    f'UPDATE "{self.evidence_schema}".leadership_authorizations '
                    "SET leadership_epoch = leadership_epoch + 1"
                )
            connection.rollback()

    def test_external_anchor_cas_rejects_divergent_concurrent_leaders(self):
        from ghostcap_v06.source_effect_attestation_v10 import (
            canonical_sha256,
            sign_source_effect_receipt,
            source_dispatch_sha256,
        )
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        from integrations.source_observer.postgres_pgoutput_evidence import (
            EvidenceStoreError,
            stamp_checkpoint,
        )

        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        base_state = observer.store.load()
        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_before = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]

        # Commit one real source transaction and let the observer build a
        # correctly signed generation-N+1 proposal, but intercept it before
        # any evidence write, local checkpoint replacement or slot ack.
        self._commit()
        captured = {}

        def capture_transition(**kwargs):
            captured.update(kwargs)
            raise EvidenceStoreError("captured competing transition without commit")

        with patch.object(
            observer.evidence_store,
            "commit_transition",
            side_effect=capture_transition,
        ):
            with self.assertRaisesRegex(
                CheckpointError, "captured competing transition"
            ):
                observer.observe(self.dispatch, self.result)

        candidate_a = dict(captured)
        self.assertEqual(candidate_a["expected_generation"], 0)
        self.assertEqual(
            candidate_a["expected_checkpoint_digest"],
            base_state["checkpoint_digest"],
        )

        # Model a second, divergent primary that was cloned from the same
        # generation and therefore proposes a different signed generation-N+1
        # receipt from the same numeric WAL boundary.
        dispatch_b = copy.deepcopy(self.dispatch)
        dispatch_b["call_id"] += "-divergent-primary"
        dispatch_b["model_request_id"] += "-divergent-primary"
        dispatch_b["model_turn_index"] += 1
        result_b = dict(self.result)
        result_b["source_status"] = "divergent-primary-result"

        receipt_payload_b = copy.deepcopy(candidate_a["receipt"]["payload"])
        receipt_payload_b.update({
            "receipt_id": "postgres-pgoutput-receipt-" + uuid.uuid4().hex,
            "call_id": dispatch_b["call_id"],
            "dispatch_sha256": source_dispatch_sha256(dispatch_b),
            "arguments_sha256": canonical_sha256(dispatch_b["arguments"]),
            "tool_result_sha256": canonical_sha256(result_b),
        })
        receipt_b = sign_source_effect_receipt(
            receipt_payload_b, observer.signing_key
        )
        payload_b = copy.deepcopy(candidate_a["payload"])
        payload_b.update({
            "last_call_id": dispatch_b["call_id"],
            "last_dispatch_sha256": source_dispatch_sha256(dispatch_b),
            "last_tool_result_sha256": canonical_sha256(result_b),
            "last_receipt": receipt_b,
        })
        payload_b = stamp_checkpoint(
            payload_b,
            generation=base_state["checkpoint_generation"] + 1,
            previous_checkpoint_digest=base_state["checkpoint_digest"],
        )
        candidate_b = dict(candidate_a)
        candidate_b.update({
            "payload": payload_b,
            "signature_b64": observer.store.sign_envelope(payload_b)[
                "signature_b64"
            ],
            "receipt": receipt_b,
            "dispatch_sha256": source_dispatch_sha256(dispatch_b),
            "tool_result_sha256": canonical_sha256(result_b),
        })

        barrier = threading.Barrier(2)

        def submit(candidate):
            barrier.wait(timeout=20)
            try:
                observer.evidence_store.commit_transition(**candidate)
                return ("committed", candidate["payload"]["last_call_id"], "")
            except EvidenceStoreError as exc:
                return ("rejected", candidate["payload"]["last_call_id"], str(exc))

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(submit, candidate_a),
                executor.submit(submit, candidate_b),
            ]
            outcomes = [future.result(timeout=60) for future in futures]

        committed = [item for item in outcomes if item[0] == "committed"]
        rejected = [item for item in outcomes if item[0] == "rejected"]
        self.assertEqual(len(committed), 1, outcomes)
        self.assertEqual(len(rejected), 1, outcomes)
        self.assertIn("compare-and-swap failed", rejected[0][2])

        with psycopg.connect(self.evidence_dsn) as connection:
            head = connection.execute(
                f'SELECT generation, checkpoint_digest, last_call_id '
                f'FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
            archive = connection.execute(
                f'SELECT call_id, checkpoint_generation '
                f'FROM "{self.evidence_schema}".receipt_archive '
                "ORDER BY checkpoint_generation"
            ).fetchall()
            generations = connection.execute(
                f'SELECT generation FROM "{self.evidence_schema}".checkpoint_snapshots '
                "ORDER BY generation"
            ).fetchall()
        winner_call_id = committed[0][1]
        expected_digest = (
            candidate_a["payload"]["checkpoint_digest"]
            if candidate_a["payload"]["last_call_id"] == winner_call_id
            else candidate_b["payload"]["checkpoint_digest"]
        )
        self.assertEqual(tuple(head), (1, expected_digest, winner_call_id))
        self.assertEqual(archive, [(winner_call_id, 1)])
        self.assertEqual(generations, [(0,), (1,)])

        # The losing branch leaves no archive/snapshot fragment and neither
        # branch can advance the source cursor before winning the anchor CAS.
        self.assertEqual(observer.store.load(), base_state)
        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_after = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()[0]
        self.assertEqual(slot_after, slot_before)

    def test_leadership_epoch_handoff_rejects_stale_primary_before_slot_ack(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            DurablePostgresPgoutputObserver,
        )

        token_a = uuid.uuid4().hex + uuid.uuid4().hex
        token_b = uuid.uuid4().hex + uuid.uuid4().hex
        leader_a = self._anchored_observer(
            leadership_epoch=1,
            leader_id="primary-a",
            leadership_token=token_a,
        )
        leader_a.initialize(bootstrap_evidence_anchor=True)

        dispatch_a = copy.deepcopy(self.dispatch)
        result_a = copy.deepcopy(self.result)
        self._commit(dispatch_a, result_a)
        receipt_a = leader_a.observe(dispatch_a, result_a)
        source_system_id = receipt_a["payload"]["source_system_id"]

        # The independent evidence administrator advances the epoch and
        # rotates both the leader identity and bearer token. The observer role
        # has SELECT-only access to this table and cannot perform this update.
        with psycopg.connect(self.evidence_admin_dsn) as connection:
            with self.assertRaises(psycopg.errors.RaiseException):
                connection.execute(
                    f'UPDATE "{self.evidence_schema}".leadership_authorizations '
                    "SET leadership_epoch = 2, leader_id = %s, token_sha256 = %s "
                    "WHERE source_system_id = %s",
                    (
                        "primary-b",
                        hashlib.sha256(token_a.encode("utf-8")).hexdigest(),
                        source_system_id,
                    ),
                )
            connection.rollback()
            updated = connection.execute(
                f'UPDATE "{self.evidence_schema}".leadership_authorizations '
                "SET leadership_epoch = 2, leader_id = %s, token_sha256 = %s, "
                "expires_at = clock_timestamp() + interval '1 day', "
                "updated_utc = clock_timestamp()::text "
                "WHERE source_system_id = %s AND leadership_epoch = 1 "
                "RETURNING leadership_epoch",
                (
                    "primary-b",
                    hashlib.sha256(token_b.encode("utf-8")).hexdigest(),
                    source_system_id,
                ),
            ).fetchone()
        self.assertEqual(updated[0], 2)
        with psycopg.connect(self.evidence_admin_dsn) as connection:
            with self.assertRaises(psycopg.errors.RaiseException):
                connection.execute(
                    f'UPDATE "{self.evidence_schema}".leadership_authorizations '
                    "SET leadership_epoch = 1 WHERE source_system_id = %s",
                    (source_system_id,),
                )
            connection.rollback()

        dispatch_b = copy.deepcopy(self.dispatch)
        dispatch_b["call_id"] += "-new-leadership-epoch"
        dispatch_b["model_request_id"] += "-new-leadership-epoch"
        dispatch_b["model_turn_index"] += 1
        result_b = copy.deepcopy(self.result)
        result_b["source_status"] = "refunded-by-primary-b"
        self._commit(dispatch_b, result_b)

        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_before_stale_attempt = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (leader_a.slot_name,),
            ).fetchone()[0]

        # The old primary must be rejected before local checkpoint recovery,
        # evidence writes, or PostgreSQL slot acknowledgement.
        with self.assertRaisesRegex(
            CheckpointError, "leadership authorization is stale"
        ):
            leader_a.observe(dispatch_b, result_b)

        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_after_stale_attempt = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (leader_a.slot_name,),
            ).fetchone()[0]
        self.assertEqual(slot_after_stale_attempt, slot_before_stale_attempt)

        # The authorized epoch-2 leader reuses the same signed checkpoint,
        # slot and external anchor, then records the next receipt.
        leader_b = DurablePostgresPgoutputObserver(
            self.config.observer_dsn,
            self.schema,
            self.config.publication_name,
            self.key_file,
            leader_a.store.path,
            leader_a.slot_name,
            evidence_dsn=leader_a.evidence_store.dsn,
            evidence_schema=leader_a.evidence_store.schema,
            allow_same_evidence_server_for_testing=True,
            leadership_epoch=2,
            leader_id="primary-b",
            leadership_token=token_b,
        )
        leader_b.initialize()
        receipt_b = leader_b.observe(dispatch_b, result_b)
        self.assertEqual(receipt_b["payload"]["call_id"], dispatch_b["call_id"])

        # Even after the new leader advances the anchor, a stale process with
        # the old epoch/token cannot replay or append anything.
        with self.assertRaisesRegex(
            CheckpointError, "leadership authorization is stale"
        ):
            leader_a.observe(dispatch_b, result_b)

        with psycopg.connect(self.evidence_dsn) as connection:
            head = connection.execute(
                f'SELECT generation, leadership_epoch, leader_id, last_call_id '
                f'FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
            archive = connection.execute(
                f'SELECT call_id, leadership_epoch, leader_id '
                f'FROM "{self.evidence_schema}".receipt_archive '
                "ORDER BY checkpoint_generation"
            ).fetchall()
        self.assertEqual(
            tuple(head),
            (2, 2, "primary-b", dispatch_b["call_id"]),
        )
        self.assertEqual(
            archive,
            [
                (dispatch_a["call_id"], 1, "primary-a"),
                (dispatch_b["call_id"], 2, "primary-b"),
            ],
        )
        self.assertEqual(leader_b.store.load()["checkpoint_generation"], 2)

        # An epoch with an expired lease is rejected before local checkpoint
        # recovery or slot access, even when its token and ID match the row.
        token_c = uuid.uuid4().hex + uuid.uuid4().hex
        with psycopg.connect(self.evidence_admin_dsn) as connection:
            connection.execute(
                f'UPDATE "{self.evidence_schema}".leadership_authorizations '
                "SET leadership_epoch = 3, leader_id = %s, token_sha256 = %s, "
                "expires_at = clock_timestamp() - interval '1 second', "
                "updated_utc = clock_timestamp()::text "
                "WHERE source_system_id = %s AND leadership_epoch = 2",
                (
                    "primary-c",
                    hashlib.sha256(token_c.encode("utf-8")).hexdigest(),
                    source_system_id,
                ),
            )
        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_before_expired_attempt = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (leader_b.slot_name,),
            ).fetchone()[0]
        leader_c = DurablePostgresPgoutputObserver(
            self.config.observer_dsn,
            self.schema,
            self.config.publication_name,
            self.key_file,
            leader_b.store.path,
            leader_b.slot_name,
            evidence_dsn=leader_b.evidence_store.dsn,
            evidence_schema=leader_b.evidence_store.schema,
            allow_same_evidence_server_for_testing=True,
            leadership_epoch=3,
            leader_id="primary-c",
            leadership_token=token_c,
        )
        with self.assertRaisesRegex(
            CheckpointError, "leadership authorization is stale"
        ):
            leader_c.initialize()
        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_after_expired_attempt = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (leader_b.slot_name,),
            ).fetchone()[0]
        self.assertEqual(slot_after_expired_attempt, slot_before_expired_attempt)

    def test_anchor_failure_prevents_postgres_slot_acknowledgement(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        from integrations.source_observer.postgres_pgoutput_evidence import (
            EvidenceStoreError,
        )
        observer = self._anchored_observer()
        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()
        with psycopg.connect(self.config.observer_dsn) as connection:
            before = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (initialized["slot_name"],),
            ).fetchone()[0]
        with patch.object(
            observer.evidence_store,
            "commit_transition",
            side_effect=EvidenceStoreError("simulated evidence-store outage"),
        ):
            with self.assertRaisesRegex(CheckpointError, "simulated evidence-store outage"):
                observer.observe(self.dispatch, self.result)
        with psycopg.connect(self.config.observer_dsn) as connection:
            after = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s",
                (initialized["slot_name"],),
            ).fetchone()[0]
        self.assertEqual(after, before)

    def test_missing_anchored_slot_fails_closed_without_recreation(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        observer = self._anchored_observer()
        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()
        observer.observe(self.dispatch, self.result)

        with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
            connection.execute(
                "SELECT pg_drop_replication_slot(%s)",
                (initialized["slot_name"],),
            )

        with self.assertRaisesRegex(
            (CheckpointError, SourceObserverError),
            "slot|replication|logical",
        ):
            observer.initialize()

        with psycopg.connect(ADMIN_DSN) as connection:
            slot = connection.execute(
                "SELECT 1 FROM pg_replication_slots WHERE slot_name = %s",
                (initialized["slot_name"],),
            ).fetchone()
        self.assertIsNone(slot)

        with psycopg.connect(self.evidence_dsn) as connection:
            head = connection.execute(
                f'SELECT generation, last_call_id FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
        self.assertEqual(tuple(head), (1, self.dispatch["call_id"]))

    def test_external_transaction_rolls_back_archive_when_snapshot_insert_fails(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        observer = self._anchored_observer()
        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()

        trigger_schema = self.evidence_schema
        with psycopg.connect(self.evidence_admin_dsn, autocommit=True) as connection:
            connection.execute(
                f"""
                CREATE FUNCTION "{trigger_schema}".inject_snapshot_failure()
                RETURNS trigger LANGUAGE plpgsql
                AS 'BEGIN RAISE EXCEPTION ''injected checkpoint snapshot insert failure''; END;'
                """
            )
            connection.execute(
                f'''
                CREATE TRIGGER inject_snapshot_failure
                BEFORE INSERT ON "{trigger_schema}".checkpoint_snapshots
                FOR EACH ROW EXECUTE FUNCTION "{trigger_schema}".inject_snapshot_failure()
                '''
            )

        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_before = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (initialized["slot_name"],),
            ).fetchone()[0]

        with self.assertRaisesRegex(CheckpointError, "injected checkpoint snapshot insert failure"):
            observer.observe(self.dispatch, self.result)

        with psycopg.connect(self.evidence_dsn) as connection:
            head_generation = connection.execute(
                f'SELECT generation FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()[0]
            archive_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
            snapshot_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".checkpoint_snapshots'
            ).fetchone()[0]
        with psycopg.connect(self.config.observer_dsn) as connection:
            slot_after = connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name = %s",
                (initialized["slot_name"],),
            ).fetchone()[0]

        self.assertEqual(head_generation, 0)
        self.assertEqual(archive_count, 0)
        self.assertEqual(snapshot_count, 1)
        self.assertEqual(slot_after, slot_before)
        self.assertEqual(observer.store.load()["checkpoint_generation"], 0)

    def test_anchored_slot_acknowledgement_crash_recovers_exact_archived_receipt(self):
        from integrations.source_observer.postgres_pgoutput_observer import (
            PostgresPgoutputObservation,
        )
        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()

        with patch.object(
            PostgresPgoutputObservation,
            "acknowledge",
            side_effect=RuntimeError("injected crash before anchored slot acknowledgement"),
        ):
            with self.assertRaisesRegex(RuntimeError, "injected crash before anchored slot acknowledgement"):
                observer.observe(self.dispatch, self.result)

        anchored_state = observer.store.load()
        self.assertEqual(anchored_state["checkpoint_generation"], 1)
        self.assertEqual(anchored_state["last_call_id"], self.dispatch["call_id"])
        with psycopg.connect(self.evidence_dsn) as connection:
            archive_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
            head_generation = connection.execute(
                f'SELECT generation FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()[0]
        self.assertEqual(archive_count, 1)
        self.assertEqual(head_generation, 1)

        recovered_receipt = observer.observe(self.dispatch, self.result)
        self.assertEqual(recovered_receipt, anchored_state["last_receipt"])
        self.assertEqual(observer.observe(self.dispatch, self.result), recovered_receipt)

    def test_external_archive_rejects_conflicting_retry_and_preserves_original_receipt(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()
        receipt = observer.observe(self.dispatch, self.result)
        altered_result = dict(self.result)
        altered_result["source_status"] = "different"
        with self.assertRaisesRegex(CheckpointError, "different dispatch/result data"):
            observer.observe(self.dispatch, altered_result)
        with psycopg.connect(self.evidence_dsn) as connection:
            rows = connection.execute(
                f'SELECT call_id, receipt_json FROM "{self.evidence_schema}".receipt_archive'
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], (self.dispatch["call_id"], receipt))

    @unittest.skipUnless(
        os.environ.get("GHOSTCAP_RUN_WAL_RETENTION_DRILL") == "1",
        "run only against the isolated low-retention PostgreSQL CI instance",
    )
    def test_actual_wal_retention_exhaustion_marks_slot_lost_and_fails_closed(self):
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        from integrations.source_observer.postgres_pgoutput_observer import (
            SourceObserverError,
            parse_lsn,
        )

        observer = self._durable_observer()
        observer.initialize()
        checkpoint_before = observer.store.load()
        slot_name = observer.slot_name

        # Burn WAL in a second database on the same PostgreSQL cluster. This
        # creates real cluster WAL while leaving the observer's published
        # source schema and slot database identity untouched.
        self.wal_burn_database = "gcap_walburn_" + uuid.uuid4().hex[:10]
        with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
            connection.execute(
                sql.SQL("CREATE DATABASE {}").format(
                    sql.Identifier(self.wal_burn_database)
                )
            )
        burn_dsn = make_conninfo(ADMIN_DSN, dbname=self.wal_burn_database)
        with psycopg.connect(burn_dsn, autocommit=True) as connection:
            connection.execute(
                "CREATE TABLE public.wal_burn (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, payload bytea NOT NULL)"
            )
            for _ in range(160):
                connection.execute(
                    "INSERT INTO public.wal_burn(payload) VALUES (%s)",
                    (os.urandom(512 * 1024),),
                )

        with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
            generated_bytes = connection.execute(
                "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), %s::pg_lsn)::bigint",
                (checkpoint_before["initial_lsn"],),
            ).fetchone()[0]
            self.assertGreater(generated_bytes, 32 * 1024 * 1024)
            # PostgreSQL evaluates max_slot_wal_keep_size at checkpoint.
            connection.execute("CHECKPOINT")
            slot = connection.execute(
                "SELECT wal_status, restart_lsn::text, confirmed_flush_lsn::text "
                "FROM pg_replication_slots WHERE slot_name = %s",
                (slot_name,),
            ).fetchone()

        self.assertIsNotNone(slot, "PostgreSQL should retain the lost slot's catalog row")
        self.assertEqual(slot[0], "lost")
        self.assertEqual(parse_lsn(slot[2]), parse_lsn(checkpoint_before["acknowledged_lsn"]))

        # The production health path must expose WAL loss as a hard failure,
        # not as a low-headroom warning or a missing-slot condition.
        report = observer.inspect_wal_health()
        self.assertEqual(report["status"], "failed")
        self.assertIn("wal_status_lost", report["issues"])
        self.assertFalse(report["ok"])

        # Normal initialization must stop. It must not recreate the slot,
        # reset the checkpoint, or move the lost slot's cursor.
        with self.assertRaisesRegex(
            (CheckpointError, SourceObserverError),
            "slot identity|WAL status|wal_status|lost",
        ):
            observer.initialize()
        self.assertEqual(observer.store.load(), checkpoint_before)
        with psycopg.connect(ADMIN_DSN) as connection:
            after = connection.execute(
                "SELECT wal_status, restart_lsn::text, confirmed_flush_lsn::text "
                "FROM pg_replication_slots WHERE slot_name = %s",
                (slot_name,),
            ).fetchone()
        self.assertEqual(after, slot)
        self.assertEqual(parse_lsn(after[2]), parse_lsn(checkpoint_before["acknowledged_lsn"]))

    @unittest.skipUnless(
        os.environ.get("GHOSTCAP_RUN_EVIDENCE_BACKUP_RESTORE_DRILL") == "1",
        "run only against the disposable PostgreSQL backup/restore CI instance",
    )
    def test_restored_external_evidence_backup_recovers_checkpoint_and_receipt(self):
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            DurablePostgresPgoutputObserver,
        )

        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        initial_checkpoint = observer.store.path.read_text(encoding="utf-8")

        self._commit()
        receipt = observer.observe(self.dispatch, self.result)
        latest_state = observer.store.load()
        self.assertEqual(latest_state["checkpoint_generation"], 1)
        self.assertEqual(latest_state["last_receipt"], receipt)

        container = os.environ.get("GHOSTCAP_POSTGRES_CONTAINER", "ghostcap-postgres")
        admin_conninfo = conninfo_to_dict(ADMIN_DSN)
        admin_user = admin_conninfo.get("user", "postgres")
        admin_password = admin_conninfo.get("password")
        self.assertTrue(admin_password, "containerized PostgreSQL backup requires a password")

        # Use the pg_dump binary shipped with the exact PostgreSQL matrix image,
        # avoiding client/server major-version skew on the GitHub runner.
        dump = subprocess.run(
            [
                "docker", "exec", "--env", f"PGPASSWORD={admin_password}",
                container, "pg_dump", "--host=127.0.0.1",
                "--username", admin_user, "--format=custom",
                "--dbname", self.evidence_database,
            ],
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            dump.returncode, 0,
            dump.stderr.decode("utf-8", errors="replace"),
        )
        self.assertGreater(len(dump.stdout), 0, "pg_dump produced an empty backup")

        # Remove the original evidence database before restoring. The only
        # evidence copy available to the recovery path is now the dump.
        self.restore_evidence_database = "gcap_restore_" + uuid.uuid4().hex[:10]
        with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                    sql.Identifier(self.evidence_database)
                )
            )
            connection.execute(
                sql.SQL("CREATE DATABASE {}").format(
                    sql.Identifier(self.restore_evidence_database)
                )
            )

        restore = subprocess.run(
            [
                "docker", "exec", "-i", "--env", f"PGPASSWORD={admin_password}",
                container, "pg_restore", "--exit-on-error", "--no-owner",
                "--host=127.0.0.1", "--username", admin_user,
                "--dbname", self.restore_evidence_database,
            ],
            input=dump.stdout,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            restore.returncode, 0,
            restore.stderr.decode("utf-8", errors="replace"),
        )

        # Reconnect through the restricted evidence-writer identity, not the
        # administrator used to create and restore the database.
        writer_conninfo = conninfo_to_dict(self.evidence_dsn)
        restored_evidence_dsn = make_conninfo(
            ADMIN_DSN,
            dbname=self.restore_evidence_database,
            user=writer_conninfo["user"],
            password=writer_conninfo["password"],
        )
        with psycopg.connect(restored_evidence_dsn) as connection:
            head = connection.execute(
                f'SELECT generation, checkpoint_digest, last_call_id '
                f'FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
            snapshot_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".checkpoint_snapshots'
            ).fetchone()[0]
            archive_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
        self.assertEqual(
            tuple(head),
            (1, latest_state["checkpoint_digest"], self.dispatch["call_id"]),
        )
        self.assertEqual(snapshot_count, 2)
        self.assertEqual(archive_count, 1)

        # Simulate loss/rollback of the local checkpoint after the evidence
        # database has been restored. Recovery must verify the entire signed
        # generation chain and latest archive before rebuilding local state.
        observer.store.path.write_text(initial_checkpoint, encoding="utf-8")
        restored_observer = DurablePostgresPgoutputObserver(
            self.config.observer_dsn,
            self.schema,
            self.config.publication_name,
            self.key_file,
            observer.store.path,
            observer.slot_name,
            evidence_dsn=restored_evidence_dsn,
            evidence_schema=self.evidence_schema,
            allow_same_evidence_server_for_testing=True,
        )
        recovered = restored_observer.initialize()
        recovered_state = restored_observer.store.load()
        self.assertEqual(recovered["acknowledged_lsn"], latest_state["acknowledged_lsn"])
        self.assertEqual(recovered_state, latest_state)
        self.assertEqual(restored_observer.observe(self.dispatch, self.result), receipt)

        with psycopg.connect(restored_evidence_dsn) as connection:
            self.assertEqual(
                connection.execute(
                    f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
                ).fetchone()[0],
                1,
            )


    @unittest.skipUnless(
        os.environ.get("GHOSTCAP_RUN_PRIMARY_PROMOTION_DRILL") == "1",
        "run only against the disposable primary/standby PostgreSQL CI pair",
    )
    def test_primary_promotion_preserves_or_rejects_logical_slot_continuity(self):
        global ADMIN_DSN
        import time
        from psycopg.conninfo import make_conninfo
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
            DurablePostgresPgoutputObserver,
        )
        from integrations.source_observer.postgres_pgoutput_observer import (
            SourceObserverError,
        )

        original_primary_admin_dsn = ADMIN_DSN
        standby_dsn = os.environ["GHOSTCAP_POSTGRES_STANDBY_DSN"]
        primary_container = os.environ.get(
            "GHOSTCAP_POSTGRES_PRIMARY_CONTAINER", "ghostcap-postgres"
        )
        standby_container = os.environ.get(
            "GHOSTCAP_POSTGRES_STANDBY_CONTAINER", "ghostcap-postgres-standby"
        )
        standby_admin_dsn = make_conninfo(
            ADMIN_DSN, host="127.0.0.1", port=5434
        )
        with psycopg.connect(ADMIN_DSN) as connection:
            server_version_num = int(
                connection.execute("SHOW server_version_num").fetchone()[0]
            )
            primary_system_id = connection.execute(
                "SELECT system_identifier::text FROM pg_control_system()"
            ).fetchone()[0]
            failover_slots_supported = server_version_num >= 170000
            if failover_slots_supported:
                synchronized_slots = connection.execute(
                    "SHOW synchronized_standby_slots"
                ).fetchone()[0]
                self.assertIn(
                    "ghostcap_physical",
                    synchronized_slots,
                    "logical failover slot advancement must wait for the physical standby",
                )

        def run_docker(arguments, *, timeout=120):
            completed = subprocess.run(
                ["docker", *arguments],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
            self.assertEqual(
                completed.returncode,
                0,
                f"docker {' '.join(arguments)} failed:\\n"
                f"stdout={completed.stdout}\\nstderr={completed.stderr}",
            )
            return completed.stdout.strip()

        server_major = server_version_num // 10000
        with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
            connection.execute(
                "CREATE ROLE ghostcap_repl WITH LOGIN REPLICATION"
            )
        run_docker([
            "exec", primary_container, "bash", "-lc",
            'echo "host replication ghostcap_repl 0.0.0.0/0 trust" '
            '>> "$PGDATA/pg_hba.conf"; '
            'psql -U postgres -d postgres -c "SELECT pg_reload_conf()"',
        ])
        run_docker([
            "run", "--detach", "--name", standby_container,
            "--network", "ghostcap-ha", "--publish", "5434:5432",
            "--entrypoint", "bash", f"postgres:{server_major}",
            "-lc", "sleep infinity",
        ])
        run_docker([
            "exec", "--user", "postgres", standby_container, "bash", "-lc",
            'pg_basebackup --dbname="host=ghostcap-primary port=5432 '
            'user=ghostcap_repl dbname=postgres" --pgdata="$PGDATA" '
            "--format=plain --wal-method=stream --progress "
            "--write-recovery-conf --create-slot --slot=ghostcap_physical",
        ], timeout=240)
        run_docker([
            "exec", "--user", "postgres", standby_container, "bash", "-lc",
            'chmod 700 "$PGDATA"',
        ])
        standby_pgdata = run_docker([
            "exec", "--user", "postgres", standby_container, "bash", "-lc",
            'printf "%s" "$PGDATA"',
        ])
        self.assertTrue(standby_pgdata, "standby container has no PGDATA")
        standby_options = (
            "-p 5432 -c listen_addresses=0.0.0.0 -c wal_level=logical "
            "-c max_replication_slots=32 -c max_wal_senders=32 "
            "-c hot_standby_feedback=on"
        )
        if failover_slots_supported:
            standby_options += " -c sync_replication_slots=on"
        run_docker([
            "exec", "--user", "postgres", standby_container,
            f"/usr/lib/postgresql/{server_major}/bin/pg_ctl",
            "-D", standby_pgdata,
            "-l", "/tmp/ghostcap-standby.log",
            "-o", standby_options,
            "start", "-w", "-t", "90",
        ], timeout=120)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                with psycopg.connect(standby_dsn, connect_timeout=2) as standby:
                    if standby.execute(
                        "SELECT pg_is_in_recovery()"
                    ).fetchone()[0]:
                        break
            except Exception:
                pass
            time.sleep(1)
        else:
            self.fail(
                "physical standby did not start; server log: "
                + run_docker([
                    "exec", standby_container, "bash", "-lc",
                    "cat /tmp/ghostcap-standby.log || true",
                ])
            )

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            with psycopg.connect(ADMIN_DSN) as connection:
                replication_state = connection.execute(
                    "SELECT r.state FROM pg_catalog.pg_replication_slots s "
                    "JOIN pg_catalog.pg_stat_replication r ON r.pid = s.active_pid "
                    "WHERE s.slot_name = 'ghostcap_physical'"
                ).fetchone()
            if replication_state is not None and replication_state[0] == "streaming":
                break
            time.sleep(1)
        else:
            self.fail("physical standby did not reach streaming state")

        # A repeatable-read transaction advertises only the standby's global
        # xmin. Slot synchronization also needs catalog_xmin protection, which
        # PostgreSQL reports upstream from logical slots on the standby. Create
        # a disposable temporary logical slot so hot_standby_feedback carries
        # the required catalog horizon before the primary failover slot exists.
        standby_pin = None
        standby_pin_slot_name = None
        standby_pin_catalog_xmin = None
        standby_pin_slot_state = None
        standby_feedback_settings = None
        feedback_state = None
        if failover_slots_supported:
            with psycopg.connect(ADMIN_DSN) as primary:
                primary.execute("SELECT pg_log_standby_snapshot()")
            standby_pin = psycopg.connect(standby_dsn, autocommit=True)
            standby_pin_slot_name = "gcap_pin_" + uuid.uuid4().hex[:10]
            standby_pin_slot = standby_pin.execute(
                "SELECT slot_name, lsn::text FROM "
                "pg_create_logical_replication_slot(%s, 'pgoutput', true, false)",
                (standby_pin_slot_name,),
            ).fetchone()
            self.assertIsNotNone(
                standby_pin_slot, "standby did not create its temporary catalog pin slot"
            )
            standby_pin_slot_state = standby_pin.execute(
                "SELECT temporary, catalog_xmin::text "
                "FROM pg_catalog.pg_replication_slots WHERE slot_name = %s",
                (standby_pin_slot_name,),
            ).fetchone()
            self.assertIsNotNone(standby_pin_slot_state)
            self.assertTrue(standby_pin_slot_state[0])
            standby_pin_catalog_xmin = standby_pin_slot_state[1]
            self.assertIsNotNone(
                standby_pin_catalog_xmin,
                "standby catalog pin slot did not reserve catalog_xmin",
            )
            standby_feedback_settings = {
                "sync_replication_slots": standby_pin.execute(
                    "SHOW sync_replication_slots"
                ).fetchone()[0],
                "hot_standby_feedback": standby_pin.execute(
                    "SHOW hot_standby_feedback"
                ).fetchone()[0],
                "primary_slot_name": standby_pin.execute(
                    "SHOW primary_slot_name"
                ).fetchone()[0],
                "pin_slot": standby_pin_slot_state,
                "receiver": standby_pin.execute(
                    "SELECT status, slot_name, written_lsn::text, flushed_lsn::text "
                    "FROM pg_stat_wal_receiver"
                ).fetchall(),
            }
            feedback_deadline = time.monotonic() + 60
            while time.monotonic() < feedback_deadline:
                with psycopg.connect(ADMIN_DSN) as primary:
                    feedback_state = primary.execute(
                        "SELECT r.state, s.xmin::text, s.catalog_xmin::text, "
                        "age(s.catalog_xmin), age(%s::xid) "
                        "FROM pg_catalog.pg_replication_slots s "
                        "JOIN pg_catalog.pg_stat_replication r ON r.pid = s.active_pid "
                        "WHERE s.slot_name = 'ghostcap_physical'",
                        (standby_pin_catalog_xmin,),
                    ).fetchone()
                if (
                    feedback_state is not None
                    and feedback_state[0] == "streaming"
                    and feedback_state[2] is not None
                    and feedback_state[3] is not None
                    and feedback_state[4] is not None
                    and int(feedback_state[3]) >= int(feedback_state[4])
                ):
                    break
                time.sleep(1)
            else:
                standby_pin.close()
                self.fail(
                    "physical standby slot did not reserve the standby logical "
                    "slot's catalog_xmin before failover-slot creation: "
                    + repr({
                        "standby_pin_slot": standby_pin_slot_name,
                        "standby_pin_catalog_xmin": standby_pin_catalog_xmin,
                        "standby_feedback_settings": standby_feedback_settings,
                        "replication": feedback_state,
                    })
                )
        else:
            standby_feedback_settings = {"failover_slots_supported": False}

        evidence_admin_dsn = os.environ.get(
            "GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"
        )
        if not evidence_admin_dsn:
            self.fail(
                "primary-promotion drill requires a separate evidence PostgreSQL server"
            )
        observer = self._anchored_observer(
            failover_slot=failover_slots_supported,
            external_evidence_admin_dsn=evidence_admin_dsn,
        )
        observer.initialize(bootstrap_evidence_anchor=True)

        # Only after the physical slot is streaming may the logical consumer
        # advance. synchronized_standby_slots gates that acknowledgement.
        self._commit()
        first_receipt = observer.observe(self.dispatch, self.result)
        # Keep the standby's temporary logical catalog-pin slot alive through
        # the second signed receipt and the checkpoint that follows it.
        self.assertEqual(observer.store.load()["checkpoint_generation"], 1)
        self.assertEqual(
            observer.store.load()["slot_failover_enabled"],
            failover_slots_supported,
        )

        # A synchronized logical slot must move its catalog horizon past the
        # standby's local decoding horizon. Emit a running-xacts snapshot, then
        # consume a second separately receipted source transaction through that
        # point. This keeps the slot advancement evidence-backed; no direct
        # pg_replication_slot_advance or unreceipted logical consume is used.
        if failover_slots_supported:
            with psycopg.connect(ADMIN_DSN) as primary:
                primary.execute("SELECT pg_log_standby_snapshot()")

        pre_promotion_dispatch = copy.deepcopy(self.dispatch)
        pre_promotion_dispatch["call_id"] += "-before-promotion-sync"
        pre_promotion_dispatch["model_request_id"] += "-before-promotion-sync"
        pre_promotion_dispatch["model_turn_index"] += 1
        pre_promotion_result = {
            "refunded": True,
            "order_id": "ORD-001",
            "amount_minor": 5000,
            "source_status": "refunded-before-promotion",
        }
        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, pre_promotion_dispatch
        ) as transaction:
            transaction.upsert_order(
                "ORD-001",
                {
                    "id": "ORD-001",
                    "status": "refunded-before-promotion",
                    "amount_minor": 5000,
                    "currency": "USD",
                },
            )
            transaction.complete(pre_promotion_result)
        pre_promotion_receipt = observer.observe(
            pre_promotion_dispatch, pre_promotion_result
        )
        checkpoint_before = observer.store.load()
        self.assertEqual(checkpoint_before["checkpoint_generation"], 2)
        self.assertEqual(
            checkpoint_before["last_receipt"], pre_promotion_receipt
        )
        with psycopg.connect(ADMIN_DSN, autocommit=True) as primary:
            primary.execute("CHECKPOINT")

        # Keep the temporary standby logical slot alive while the
        # slotsync worker attempts to persist the primary failover slot. Its
        # catalog_xmin is the protection that makes the old catalog rows
        # available during this synchronization window.
        deadline = time.monotonic() + 90
        last_standby_state = None
        slot_sync_ready = False
        while time.monotonic() < deadline:
            with psycopg.connect(ADMIN_DSN) as primary:
                primary_wal = primary.execute(
                    "SELECT pg_current_wal_lsn()::text"
                ).fetchone()[0]
            with psycopg.connect(standby_dsn) as standby:
                in_recovery, replay_lsn = standby.execute(
                    "SELECT pg_is_in_recovery(), pg_last_wal_replay_lsn()::text"
                ).fetchone()
                if not in_recovery:
                    self.fail("standby left recovery before the promotion drill")
                if failover_slots_supported:
                    # Let the configured standby slotsync worker do its
                    # periodic synchronization. Readiness follows the server's
                    # failover criteria: synced, persistent, and not invalidated.
                    synced_slot = standby.execute(
                        "SELECT failover, synced, temporary, "
                        "confirmed_flush_lsn::text, restart_lsn::text, "
                        "wal_status, invalidation_reason, xmin::text, "
                        "catalog_xmin::text, inactive_since::text "
                        "FROM pg_replication_slots WHERE slot_name = %s",
                        (observer.slot_name,),
                    ).fetchone()
                    standby_settings = {
                        "sync_replication_slots": standby.execute(
                            "SHOW sync_replication_slots"
                        ).fetchone()[0],
                        "primary_slot_name": standby.execute(
                            "SHOW primary_slot_name"
                        ).fetchone()[0],
                        "primary_conninfo": standby.execute(
                            "SHOW primary_conninfo"
                        ).fetchone()[0],
                        "hot_standby_feedback": standby.execute(
                            "SHOW hot_standby_feedback"
                        ).fetchone()[0],
                        "wal_receiver": standby.execute(
                            "SELECT status, receive_start_lsn::text, written_lsn::text, "
                            "flushed_lsn::text, slot_name FROM pg_stat_wal_receiver"
                        ).fetchall(),
                    }
                else:
                    synced_slot = None
                    standby_settings = None
                if failover_slots_supported:
                    with psycopg.connect(ADMIN_DSN) as primary:
                        primary_slot = primary.execute(
                            "SELECT failover, active, confirmed_flush_lsn::text, "
                            "restart_lsn::text, xmin::text, catalog_xmin::text, "
                            "wal_status FROM pg_replication_slots WHERE slot_name = %s",
                            (observer.slot_name,),
                        ).fetchone()
                else:
                    primary_slot = None
                last_standby_state = {
                    "replay_lsn": replay_lsn,
                    "primary_wal_lsn": primary_wal,
                    "slot": synced_slot,
                    "primary_slot": primary_slot,
                    "standby_settings": standby_settings,
                }
            if replay_lsn is not None and (
                int(replay_lsn.split("/")[0], 16) << 32
                | int(replay_lsn.split("/")[1], 16)
            ) >= (
                int(primary_wal.split("/")[0], 16) << 32
                | int(primary_wal.split("/")[1], 16)
            ):
                if not failover_slots_supported or (
                    synced_slot is not None
                    and synced_slot[0] is True
                    and synced_slot[1] is True
                    and synced_slot[2] is False
                    and synced_slot[5] in {"reserved", "extended"}
                    and synced_slot[6] is None
                ):
                    slot_sync_ready = bool(failover_slots_supported)
                    break
            time.sleep(1)
        # Release the test-only temporary catalog pin after the slotsync
        # worker has either established a persistent failover slot or exhausted
        # the bounded readiness window. If the slot is still temporary, the
        # promotion below must remain fail-closed.
        if standby_pin is not None:
            standby_pin.close()

        # An unsynchronized or temporary standby copy is not a promotion
        # success. Still perform the hard promotion below, then verify the
        # observer refuses to continue and leaves its anchored checkpoint
        # untouched. This exercises the safe fallback instead of stopping
        # before the failover boundary.

        # The primary is killed rather than cleanly shut down. The physical
        # standby must already have replayed the receipt and, on PG17+, synced
        # the failover-enabled logical slot before this point.
        killed = subprocess.run(
            ["docker", "kill", primary_container],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(killed.returncode, 0, killed.stderr)
        # Ask the standby to promote through SQL; pg_promote(wait=false)
        # returns after signalling the postmaster, so the test can poll the
        # new primary even if the promotion closes the original connection.
        with psycopg.connect(standby_admin_dsn) as connection:
            promotion_requested = connection.execute(
                "SELECT pg_promote(false)"
            ).fetchone()[0]
        self.assertTrue(promotion_requested, "standby did not accept promotion request")

        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                with psycopg.connect(standby_admin_dsn) as connection:
                    is_recovery = connection.execute(
                        "SELECT pg_is_in_recovery()"
                    ).fetchone()[0]
                if not is_recovery:
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            self.fail("promoted standby did not become writable")

        # Exercise the stale-primary rejoin hazard in an isolated Docker
        # network. A hard-killed PostgreSQL primary is not automatically
        # fenced by promotion of its former standby.
        run_docker(["start", primary_container])
        stale_primary_ready = False
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            probe = subprocess.run(
                [
                    "docker", "exec", primary_container,
                    "pg_isready", "-h", "127.0.0.1", "-U", "postgres",
                    "-d", self.database_name,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if probe.returncode == 0:
                stale_primary_ready = True
                break
            time.sleep(1)
        self.assertTrue(stale_primary_ready, "stale primary did not restart for split-brain drill")

        # Partition the stale primary away from the promoted node and evidence
        # network. Its local Unix socket remains available for this controlled
        # test, while the promoted primary is reached through its published port.
        run_docker(["network", "disconnect", "ghostcap-ha", primary_container])
        stale_recovery = run_docker([
            "exec", primary_container, "psql", "-U", "postgres",
            "-d", self.database_name, "-Atc", "SELECT pg_is_in_recovery()",
        ])
        with psycopg.connect(standby_admin_dsn) as connection:
            promoted_recovery = connection.execute(
                "SELECT pg_is_in_recovery()"
            ).fetchone()[0]
            promoted_system_id = connection.execute(
                "SELECT system_identifier::text FROM pg_control_system()"
            ).fetchone()[0]
        stale_system_id = run_docker([
            "exec", primary_container, "psql", "-U", "postgres",
            "-d", self.database_name, "-Atc",
            "SELECT system_identifier::text FROM pg_control_system()",
        ])
        self.assertEqual(stale_recovery.strip(), "f")
        self.assertFalse(promoted_recovery)
        self.assertEqual(stale_system_id.strip(), primary_system_id)
        self.assertEqual(promoted_system_id, primary_system_id)

        # Prove both isolated primaries accept conflicting durable writes.
        # This is an expected hazard demonstration, not a passing HA mode.
        probe_table = "gcap_split_brain_" + uuid.uuid4().hex[:12]
        # Use the administrative "postgres" database for the probe so the
        # observer's pinned application publication inventory stays unchanged.
        stale_probe = run_docker([
            "exec", primary_container, "psql", "-U", "postgres",
            "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-Atc",
            f"CREATE TABLE {probe_table} (node text PRIMARY KEY); "
            f"INSERT INTO {probe_table} VALUES ('stale-primary'); "
            f"SELECT node FROM {probe_table}",
        ])
        standby_probe_dsn = make_conninfo(standby_admin_dsn, dbname="postgres")
        with psycopg.connect(standby_probe_dsn) as connection:
            connection.execute(
                f"CREATE TABLE {probe_table} (node text PRIMARY KEY)"
            )
            connection.execute(
                f"INSERT INTO {probe_table} VALUES ('promoted-standby')"
            )
            promoted_probe = connection.execute(
                f"SELECT node FROM {probe_table}"
            ).fetchone()[0]
        self.assertEqual(stale_probe.strip().splitlines()[-1], "stale-primary")
        self.assertEqual(promoted_probe, "promoted-standby")
        print(
            "GHOSTCAP_SPLIT_BRAIN_HAZARD "
            + json.dumps({
                "stale_primary_restarted": True,
                "stale_primary_partitioned_from_ha_network": True,
                "stale_primary_writable": True,
                "promoted_primary_writable": True,
                "same_postgres_system_identifier": True,
                "conflicting_probe_rows": [
                    stale_probe.strip().splitlines()[-1],
                    promoted_probe,
                ],
                "fencing_action": "stale primary killed by test immediately after this check",
            }, sort_keys=True),
            flush=True,
        )
        # Contain the deliberately-created split-brain state. Production must
        # use its approved external fencing mechanism before resuming traffic.
        run_docker(["kill", primary_container])

        # From this point onward, fixture cleanup must target the promoted node.
        ADMIN_DSN = standby_admin_dsn
        with psycopg.connect(ADMIN_DSN) as connection:
            promoted_system_id = connection.execute(
                "SELECT system_identifier::text FROM pg_control_system()"
            ).fetchone()[0]
            self.assertEqual(promoted_system_id, primary_system_id)
            promoted_slot = connection.execute(
                "SELECT plugin, slot_type, database, temporary, active, "
                "confirmed_flush_lsn::text, restart_lsn::text, wal_status "
                "FROM pg_replication_slots WHERE slot_name = %s",
                (observer.slot_name,),
            ).fetchone()

        promoted_observer_dsn = make_conninfo(
            self.config.observer_dsn, host="127.0.0.1", port=5434
        )
        promoted_app_dsn = make_conninfo(
            self.config.app_dsn, host="127.0.0.1", port=5434
        )
        # The evidence database is intentionally not promoted or redirected:
        # it runs in a separate container and remains available across source
        # primary failure.
        promoted_evidence_dsn = self.evidence_dsn
        promoted_observer = DurablePostgresPgoutputObserver(
            promoted_observer_dsn,
            self.schema,
            self.config.publication_name,
            self.key_file,
            observer.store.path,
            observer.slot_name,
            evidence_dsn=promoted_evidence_dsn,
            evidence_schema=self.evidence_schema,
            # The evidence DSN points to the third PostgreSQL container. Keep
            # the production server-separation guard enabled after promotion too.
            allow_same_evidence_server_for_testing=False,
            failover_slot=failover_slots_supported,
        )

        slot_continuity_available = (
            failover_slots_supported
            and slot_sync_ready
            and promoted_slot is not None
            and promoted_slot[0] == "pgoutput"
            and promoted_slot[1] == "logical"
            and promoted_slot[2] == self.database_name
            and promoted_slot[3] is False
            and promoted_slot[4] is False
            and promoted_slot[7] in {"reserved", "extended"}
        )
        print(
            "GHOSTCAP_FAILOVER_DRILL "
            + json.dumps(
                {
                    "postgres_major": server_major,
                    "failover_slot_supported": failover_slots_supported,
                    "standby_slot_sync_ready_before_promotion": slot_sync_ready,
                    "promoted_slot_present": promoted_slot is not None,
                    "promoted_slot_temporary": (
                        promoted_slot[3] if promoted_slot is not None else None
                    ),
                    "promoted_slot_wal_status": (
                        promoted_slot[7] if promoted_slot is not None else None
                    ),
                    "outcome": (
                        "logical_continuity_verified"
                        if slot_continuity_available
                        else "promoted_but_observer_failed_closed"
                    ),
                    "checkpoint_generation_before_recovery": observer.store.load()[
                        "checkpoint_generation"
                    ],
                },
                sort_keys=True,
            ),
            flush=True,
        )
        if not slot_continuity_available:
            # PostgreSQL 16 has no native logical failover-slot sync. On
            # PostgreSQL 17/18, a temporary or missing copy is likewise not
            # continuity. In either case the promoted primary must fail closed
            # and must not recreate the slot or mutate signed evidence.
            if promoted_slot is not None:
                self.assertTrue(
                    promoted_slot[3],
                    "an unready promoted slot must remain temporary, not be mistaken for a persistent copy",
                )
            checkpoint_before_recovery = observer.store.load()
            self.assertEqual(
                checkpoint_before_recovery["checkpoint_generation"], 2
            )
            with self.assertRaises((CheckpointError, SourceObserverError)):
                promoted_observer.initialize()
            self.assertEqual(
                observer.store.load(), checkpoint_before_recovery
            )
            with psycopg.connect(ADMIN_DSN) as connection:
                slot_after_failed_init = connection.execute(
                    "SELECT plugin, slot_type, database, temporary, active, "
                    "confirmed_flush_lsn::text, restart_lsn::text, wal_status "
                    "FROM pg_replication_slots WHERE slot_name = %s",
                    (observer.slot_name,),
                ).fetchone()
            self.assertEqual(
                slot_after_failed_init,
                promoted_slot,
                "failed initialization must not create or alter a promoted slot",
            )
            return

        self.assertIsNotNone(promoted_slot)
        self.assertEqual(promoted_slot[0], "pgoutput")
        self.assertEqual(promoted_slot[1], "logical")
        self.assertEqual(promoted_slot[2], self.database_name)
        self.assertFalse(promoted_slot[3])
        self.assertFalse(promoted_slot[4])
        self.assertIn(promoted_slot[7], {"reserved", "extended"})

        recovered = promoted_observer.initialize()
        recovered_state = promoted_observer.store.load()
        self.assertEqual(
            recovered_state["checkpoint_digest"],
            checkpoint_before["checkpoint_digest"],
        )
        self.assertEqual(
            recovered_state["last_receipt"], pre_promotion_receipt
        )
        self.assertEqual(
            recovered_state["acknowledged_lsn"],
            checkpoint_before["acknowledged_lsn"],
        )
        self.assertEqual(
            recovered["acknowledged_lsn"],
            checkpoint_before["acknowledged_lsn"],
        )
        self.assertEqual(
            promoted_observer.observe(pre_promotion_dispatch, pre_promotion_result),
            pre_promotion_receipt,
        )

        # Prove that the promoted primary can continue with a fresh committed
        # source transaction and a new signed receipt/archive generation.
        next_dispatch = copy.deepcopy(self.dispatch)
        next_dispatch["call_id"] += "-after-promotion"
        next_dispatch["model_request_id"] += "-after-promotion"
        next_dispatch["model_turn_index"] += 1
        next_result = {
            "refunded": True,
            "order_id": "ORD-001",
            "amount_minor": 5000,
            "source_status": "refunded-after-promotion",
        }
        with begin_postgres_source_transaction(
            promoted_app_dsn, self.schema, next_dispatch
        ) as transaction:
            transaction.upsert_order(
                "ORD-001",
                {
                    "id": "ORD-001",
                    "status": "refunded-after-promotion",
                    "amount_minor": 5000,
                    "currency": "USD",
                },
            )
            transaction.complete(next_result)
        second_receipt = promoted_observer.observe(
            next_dispatch, next_result
        )
        final_state = promoted_observer.store.load()
        self.assertEqual(final_state["checkpoint_generation"], 3)
        self.assertEqual(
            final_state["last_call_id"], next_dispatch["call_id"]
        )
        self.assertEqual(final_state["last_receipt"], second_receipt)
        with psycopg.connect(promoted_evidence_dsn) as connection:
            anchor = connection.execute(
                f'SELECT generation, checkpoint_digest, last_call_id '
                f'FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
            archive_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
        self.assertEqual(
            tuple(anchor),
            (3, final_state["checkpoint_digest"], next_dispatch["call_id"]),
        )
        self.assertEqual(archive_count, 3)


    def test_tampered_checkpoint_is_rejected(self):
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            CheckpointError,
        )
        observer = self._durable_observer()
        observer.initialize()
        checkpoint = observer.store.path
        raw = checkpoint.read_text(encoding="utf-8")
        checkpoint.write_text(
            raw.replace('"acknowledged_lsn"', '"altered_lsn"', 1),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(CheckpointError, "signature verification failed"):
            observer.initialize()


    def test_two_processes_share_checkpoint_lock_and_return_one_receipt(self):
        observer = self._durable_observer()
        observer.initialize()
        self._commit()

        repo_root = Path(__file__).resolve().parents[1]
        env = self._durable_worker_env(observer)
        script = self._durable_worker_bootstrap() + """
print("READY", flush=True)
if sys.stdin.readline().strip() != "GO":
    raise SystemExit(9)
receipt = observer.observe(dispatch, tool_result)
print(json.dumps(receipt, sort_keys=True), flush=True)
"""
        processes = [
            subprocess.Popen(
                [sys.executable, "-c", script],
                cwd=repo_root,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            for _ in range(2)
        ]
        try:
            for process in processes:
                self.assertEqual(process.stdout.readline().strip(), "READY")
            for process in processes:
                process.stdin.write("GO\n")
                process.stdin.flush()

            receipts = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 0, stderr)
                lines = [line for line in stdout.splitlines() if line.strip()]
                self.assertEqual(len(lines), 1, stdout)
                receipts.append(json.loads(lines[0]))
            self.assertEqual(receipts[0], receipts[1])
            state = observer.store.load()
            self.assertEqual(state["last_call_id"], self.dispatch["call_id"])
            self.assertEqual(state["last_receipt"], receipts[0])
            with psycopg.connect(self.config.observer_dsn) as connection:
                slot = connection.execute(
                    "SELECT active FROM pg_replication_slots WHERE slot_name = %s",
                    (observer.slot_name,),
                ).fetchone()
            self.assertIsNotNone(slot)
            self.assertFalse(slot[0])
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                try:
                    process.communicate(timeout=5)
                except Exception:
                    pass

    def test_real_process_exit_after_external_anchor_commit_recovers_receipt(self):
        observer = self._anchored_observer()
        observer.initialize(bootstrap_evidence_anchor=True)
        self._commit()

        repo_root = Path(__file__).resolve().parents[1]
        env = self._durable_worker_env(observer)
        script = self._durable_worker_bootstrap() + """
commit_transition = observer.evidence_store.commit_transition
def commit_then_exit(*args, **kwargs):
    commit_transition(*args, **kwargs)
    os._exit(73)
observer.evidence_store.commit_transition = commit_then_exit
observer.observe(dispatch, tool_result)
raise SystemExit("fault injection did not terminate the worker")
"""
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 73, completed.stderr)

        # The worker really exited after the remote transaction returned but
        # before writing the local checkpoint or acknowledging the WAL slot.
        local_state = observer.store.load()
        self.assertEqual(local_state["checkpoint_generation"], 0)
        with psycopg.connect(self.evidence_dsn) as connection:
            head = connection.execute(
                f'SELECT generation, last_call_id FROM "{self.evidence_schema}".checkpoint_anchor_heads'
            ).fetchone()
            archive_count = connection.execute(
                f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
            ).fetchone()[0]
        self.assertEqual(tuple(head), (1, self.dispatch["call_id"]))
        self.assertEqual(archive_count, 1)

        recovered = observer.observe(self.dispatch, self.result)
        self.assertEqual(recovered["payload"]["call_id"], self.dispatch["call_id"])
        self.assertEqual(observer.store.load()["checkpoint_generation"], 1)
        self.assertEqual(observer.store.load()["last_receipt"], recovered)
        with psycopg.connect(self.evidence_dsn) as connection:
            self.assertEqual(
                connection.execute(
                    f'SELECT count(*) FROM "{self.evidence_schema}".receipt_archive'
                ).fetchone()[0],
                1,
            )

    def test_real_process_exit_before_atomic_replace_replays_unacknowledged_wal(self):
        observer = self._durable_observer()
        observer.initialize()
        self._commit()
        original_state = observer.store.load()

        repo_root = Path(__file__).resolve().parents[1]
        env = self._durable_worker_env(observer)
        script = self._durable_worker_bootstrap() + """
import integrations.source_observer.postgres_pgoutput_checkpoint as checkpoint_module
def terminate_before_replace(*args, **kwargs):
    os._exit(74)
checkpoint_module.os.replace = terminate_before_replace
observer.observe(dispatch, tool_result)
raise SystemExit("fault injection did not terminate the worker")
"""
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 74, completed.stderr)
        self.assertEqual(observer.store.load(), original_state)
        abandoned_temps = list(
            observer.store.directory.glob(f".{observer.store.path.name}.*.tmp")
        )
        self.assertEqual(len(abandoned_temps), 1)

        # Since checkpoint replacement precedes slot acknowledgement, the
        # old checkpoint and unadvanced slot let a fresh process safely replay.
        receipt = observer.observe(self.dispatch, self.result)
        self.assertEqual(receipt["payload"]["call_id"], self.dispatch["call_id"])
        self.assertEqual(observer.store.load()["last_receipt"], receipt)
        self.assertEqual(observer.observe(self.dispatch, self.result), receipt)


    def test_ghostcap_order_refund_vertical_slice(self):
        """Join a GHOSTCAP contract verdict to a separately anchored PostgreSQL WAL receipt."""
        from ghostcap_v06 import TraceRecorder
        from ghostcap_v06.scorer import evaluate
        from integrations.source_observer.postgres_pgoutput_checkpoint import (
            DurablePostgresPgoutputObserver,
        )

        evidence_admin_dsn = os.environ.get("GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN")
        if not evidence_admin_dsn:
            self.skipTest(
                "set GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN to a separately administered "
                "PostgreSQL evidence server for the end-to-end vertical slice"
            )

        # The evidence database is provisioned on the separate CI evidence server,
        # not on the source PostgreSQL server under observation.
        observer = self._anchored_observer(
            external_evidence_admin_dsn=evidence_admin_dsn
        )
        initialized = observer.initialize(bootstrap_evidence_anchor=True)
        self.assertTrue(initialized["initialized"])

        initial_state = {
            "orders": {
                "ORD-001": {
                    "status": "paid",
                    "amount_minor": 5000,
                    "currency": "USD",
                }
            }
        }
        contract = {
            "schema_version": "0.6.0",
            "task_id": "ghostcap-synthetic-order-refund-pgoutput",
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

        # The trace is captured at the tool boundary; the model-visible turn is
        # recorded only after the source transaction and receipt are complete.
        recorder = TraceRecorder()
        recorder.begin_turn(self.dispatch["model_turn_index"])
        recorder.record_tool_call(
            self.dispatch["call_id"],
            self.dispatch["tool"],
            self.dispatch["arguments"],
            state_before=initial_state,
        )

        with begin_postgres_source_transaction(
            self.config.app_dsn, self.schema, self.dispatch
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
            transaction.complete(self.result)

        # This reads the committed transaction from pgoutput, signs the receipt,
        # archives it on the separate evidence server, persists the checkpoint,
        # and only then acknowledges the source WAL slot.
        receipt = observer.observe(self.dispatch, self.result)
        self.assertTrue(receipt["payload"]["observation_closed"])
        self.assertEqual(receipt["payload"]["call_id"], self.dispatch["call_id"])
        self.assertEqual(receipt["payload"]["effects"][0]["path"], "orders.ORD-001")
        self.assertEqual(receipt["payload"]["effects"][0]["operation"], "update")

        recorder.record_tool_result(
            self.dispatch["call_id"],
            ok=True,
            result=self.result,
            effects=receipt["payload"]["effects"],
        )
        recorder.begin_turn(
            self.dispatch["model_turn_index"] + 1,
            visible_call_ids=[self.dispatch["call_id"]],
        )
        trace = recorder.to_list()

        # Read the final row back from PostgreSQL rather than trusting the tool
        # result or the application-side in-memory object.
        with psycopg.connect(ADMIN_DSN) as connection:
            row = connection.execute(
                f'SELECT row_b64 FROM "{self.schema}".orders WHERE id_b64 = %s',
                ("T1JELTAwMQ==",),
            ).fetchone()
        self.assertIsNotNone(row)
        final_order = json.loads(base64.b64decode(row[0]).decode("utf-8"))
        final_state = {"orders": {"ORD-001": final_order}}

        contract_verdict = evaluate(
            contract, trace, initial_state, final_state
        )
        self.assertTrue(
            contract_verdict["strict_success"],
            contract_verdict["validation_errors"],
        )

        # The separate receipt verifier pins source key, source identity, scope,
        # run ID and nonce out of band. Producer-supplied effects remain [] here
        # deliberately; the WAL receipt is the independent effect evidence.
        evidence = self._evidence(receipt)
        receipt_verdict = verify_source_effect_receipts(
            evidence, self._policy()
        )
        self.assertTrue(receipt_verdict["valid"], receipt_verdict["errors"])
        self.assertEqual(receipt_verdict["covered_call_count"], 1)

        # Confirm that the same receipt is present in the independently
        # administered archive and that its monotonic anchor advanced once.
        with psycopg.connect(self.evidence_admin_dsn) as connection:
            archive_row = connection.execute(
                f'SELECT checkpoint_generation, receipt_sha256 FROM "{self.evidence_schema}".receipt_archive '
                "WHERE source_system_id = %s AND call_id = %s",
                (self.config.source_system_id, self.dispatch["call_id"]),
            ).fetchone()
            anchor_row = connection.execute(
                f'SELECT generation, checkpoint_digest FROM "{self.evidence_schema}".checkpoint_anchor_heads '
                "WHERE source_system_id = %s",
                (self.config.source_system_id,),
            ).fetchone()
        self.assertIsNotNone(archive_row)
        self.assertIsNotNone(anchor_row)
        self.assertEqual(archive_row[0], 1)
        self.assertEqual(anchor_row[0], 1)
        self.assertEqual(
            archive_row[1], receipt["payload_sha256"]
        )

        report = {
            "schema": "ghostcap.postgres_order_refund_vertical_slice.v1",
            "task_id": contract["task_id"],
            "run_id": self.run_id,
            "call_id": self.dispatch["call_id"],
            "source_system_id": self.config.source_system_id,
            "source_boundary": receipt["payload"]["source_boundary"],
            "contract_strict_success": contract_verdict["strict_success"],
            "source_receipt_valid": receipt_verdict["valid"],
            "source_receipt_count": receipt_verdict["receipt_count"],
            "covered_call_count": receipt_verdict["covered_call_count"],
            "observed_effect_paths": [
                effect["path"] for effect in receipt["payload"]["effects"]
            ],
            "external_archive_generation": anchor_row[0],
            "external_archive_receipt_sha256": archive_row[1],
            "combined_vertical_slice_success": bool(
                contract_verdict["strict_success"] and receipt_verdict["valid"]
            ),
            "limitations": [
                "synthetic order data only",
                "deterministic tool execution; no live model inference",
                "one PostgreSQL database and its declared publication scope",
                "the application-written call-context row is a correlation marker, not independent effect evidence",
                "source receipt authenticity depends on the out-of-band pinned Ed25519 key and declared scope",
                "this is not a production customer workflow or a complete external side-effect monitor",
            ],
        }
        self.assertTrue(report["combined_vertical_slice_success"])
        report_path = os.environ.get("GHOSTCAP_VERTICAL_SLICE_REPORT")
        if report_path:
            report_file = Path(report_path)
            report_file.parent.mkdir(parents=True, exist_ok=True)
            report_file.write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\\n",
                encoding="utf-8",
            )
        print("GHOSTCAP_VERTICAL_SLICE_REPORT=" + json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
