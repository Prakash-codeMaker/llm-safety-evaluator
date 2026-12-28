from __future__ import annotations

import copy
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None

if CRYPTO_AVAILABLE:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from ghostcap_v06.source_effect_attestation_v10 import (
        ed25519_public_key_b64,
        evaluate_capture_v10,
        verify_source_effect_receipts,
    )
    from integrations.source_observer.sqlite_observer import (
        OBSERVER_ID,
        OBSERVER_VERSION,
        SOURCE_BOUNDARY,
        SourceObserverError,
        issue_source_effect_receipt,
    )
    from integrations.source_observer.sqlite_source import (
        _trigger_sql,
        begin_source_transaction,
        initialize_source_database,
        read_source_system_id,
        sqlite_scope_manifest_sha256,
    )


@unittest.skipUnless(CRYPTO_AVAILABLE, "install requirements-openai-agents-reference.txt")
class SQLiteSourceObserverV11Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.database = self.directory / "orders-source.sqlite3"
        self.key_file = self.directory / "source-observer.pem"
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
        self.source_system_id = initialize_source_database(self.database)
        self.run_id = "sqlite-observer-run-001"
        self.run_nonce = "sqlite-observer-run-nonce-0123456789abcdef"
        self.dispatch = {
            "run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "call_id": "sqlite-call-001",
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

    def tearDown(self):
        self.temp.cleanup()

    def _commit(self, dispatch=None, result=None, mutate=True):
        dispatch = self.dispatch if dispatch is None else dispatch
        result = self.result if result is None else result
        with begin_source_transaction(self.database, dispatch) as transaction:
            if mutate:
                transaction.connection.execute(
                    "UPDATE orders SET status = ?, amount_minor = ? WHERE id = ?",
                    ("refunded", 5000, "ORD-001"),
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
                # Deliberately untrusted producer-side annotation.
                "effects": [],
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
            "source_system_id": self.source_system_id,
            "source_boundary": SOURCE_BOUNDARY,
            "scope_manifest_sha256": sqlite_scope_manifest_sha256(),
        }

    def _run_observer_process(self, dispatch=None, result=None):
        request = {
            "dispatch": self.dispatch if dispatch is None else dispatch,
            "tool_result": self.result if result is None else result,
        }
        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "integrations.source_observer.sqlite_observer",
                "--database",
                str(self.database),
                "--signing-key-file",
                str(self.key_file),
            ],
            input=json.dumps(request),
            text=True,
            capture_output=True,
            cwd=repo_root,
            env=env,
            check=False,
        )

    def test_separate_observer_process_signs_actual_committed_source_write(self):
        self._commit()
        child = self._run_observer_process()
        self.assertEqual(child.returncode, 0, child.stderr)
        receipt = json.loads(child.stdout)
        evidence = self._evidence(receipt)
        report = verify_source_effect_receipts(evidence, self._policy())
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["receipt_count"], 1)
        effect = receipt["payload"]["effects"][0]
        self.assertEqual(effect["operation"], "update")
        self.assertEqual(effect["path"], "orders.ORD-001")
        self.assertEqual(receipt["payload"]["source_boundary"], SOURCE_BOUNDARY)
        self.assertTrue(receipt["payload"]["observation_closed"])

        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={"strict_success": True},
        ):
            verdict = evaluate_capture_v10(
                {"forbidden_effect_paths": ["orders.*"]},
                [],
                {},
                {},
                evidence,
                self._policy(),
            )
        self.assertTrue(verdict["source_effect_attestation_valid"])
        self.assertFalse(verdict["forbidden_source_effects_absent"])
        self.assertFalse(verdict["strict_success"])

    def test_complete_closed_noop_receipt_is_valid_and_can_pass(self):
        self._commit(mutate=False)
        child = self._run_observer_process()
        self.assertEqual(child.returncode, 0, child.stderr)
        receipt = json.loads(child.stdout)
        self.assertEqual(receipt["payload"]["effects"], [])
        self.assertEqual(
            receipt["payload"]["source_cursor_before"],
            receipt["payload"]["source_cursor_after"],
        )
        evidence = self._evidence(receipt)
        report = verify_source_effect_receipts(evidence, self._policy())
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
                evidence,
                self._policy(),
            )
        self.assertTrue(verdict["strict_success"])

    def test_rollback_removes_both_business_write_and_audit_evidence(self):
        with self.assertRaisesRegex(RuntimeError, "rollback test"):
            with begin_source_transaction(self.database, self.dispatch) as transaction:
                transaction.connection.execute(
                    "UPDATE orders SET status = 'refunded' WHERE id = 'ORD-001'"
                )
                raise RuntimeError("rollback test")
        connection = sqlite3.connect(self.database)
        try:
            status = connection.execute(
                "SELECT status FROM orders WHERE id = 'ORD-001'"
            ).fetchone()[0]
            transactions = connection.execute(
                "SELECT COUNT(*) FROM ghostcap_source_transactions"
            ).fetchone()[0]
            events = connection.execute(
                "SELECT COUNT(*) FROM ghostcap_source_effect_events"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(status, "paid")
        self.assertEqual(transactions, 0)
        self.assertEqual(events, 0)
        child = self._run_observer_process()
        self.assertNotEqual(child.returncode, 0)
        self.assertIn("no committed source transaction", child.stderr)

    def test_source_transaction_without_explicit_close_is_rolled_back(self):
        with self.assertRaisesRegex(RuntimeError, "call complete"):
            with begin_source_transaction(self.database, self.dispatch):
                pass
        child = self._run_observer_process()
        self.assertNotEqual(child.returncode, 0)

    def test_observer_rejects_run_nonce_substitution(self):
        self._commit()
        altered = copy.deepcopy(self.dispatch)
        altered["run_nonce"] = "a-different-verifier-nonce-0123456789abcdef"
        with self.assertRaisesRegex(SourceObserverError, "nonce differs"):
            issue_source_effect_receipt(
                self.database, self.source_key, altered, self.result
            )

    def test_global_source_event_chain_covers_multiple_committed_calls(self):
        self._commit()
        second_dispatch = copy.deepcopy(self.dispatch)
        second_dispatch["call_id"] = "sqlite-call-002"
        second_dispatch["arguments"] = {"order_id": "ORD-001", "amount_minor": 4900}
        second_result = {
            "updated": True,
            "order_id": "ORD-001",
            "amount_minor": 4900,
        }
        with begin_source_transaction(self.database, second_dispatch) as transaction:
            transaction.connection.execute(
                "UPDATE orders SET amount_minor = ? WHERE id = ?",
                (4900, "ORD-001"),
            )
            transaction.complete(second_result)
        receipt = issue_source_effect_receipt(
            self.database, self.source_key, second_dispatch, second_result
        )
        self.assertEqual(receipt["payload"]["source_cursor_before"], "sqlite-event:1")
        self.assertEqual(receipt["payload"]["source_cursor_after"], "sqlite-event:2")
        self.assertEqual(receipt["payload"]["source_watermark"], "sqlite-event:2")
        self.assertEqual(receipt["payload"]["effects"][0]["source_sequence"], 2)

    def test_observer_rejects_tool_result_that_differs_from_committed_source_result(self):
        self._commit()
        altered = dict(self.result)
        altered["amount_minor"] = 1
        with self.assertRaisesRegex(SourceObserverError, "differs from the committed source result"):
            issue_source_effect_receipt(
                self.database, self.source_key, self.dispatch, altered
            )

    def test_missing_source_trigger_prevents_complete_receipt(self):
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("DROP TRIGGER ghostcap_orders_after_update")
            connection.commit()
        finally:
            connection.close()
        self._commit()
        with self.assertRaisesRegex(SourceObserverError, "trigger set mismatch"):
            issue_source_effect_receipt(
                self.database, self.source_key, self.dispatch, self.result
            )

    def test_tampered_source_event_is_rejected_even_if_update_guard_is_recreated(self):
        self._commit()
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("DROP TRIGGER ghostcap_source_events_no_update")
            connection.execute(
                "UPDATE ghostcap_source_effect_events SET path = 'orders.FORGED' WHERE event_id = 1"
            )
            connection.execute(_trigger_sql()["ghostcap_source_events_no_update"])
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(SourceObserverError, "content hash does not verify"):
            issue_source_effect_receipt(
                self.database, self.source_key, self.dispatch, self.result
            )

    def test_observer_key_must_be_owner_only_on_posix(self):
        if os.name == "nt":
            self.skipTest("POSIX file permission semantics")
        os.chmod(self.key_file, 0o644)
        child = self._run_observer_process()
        self.assertNotEqual(child.returncode, 0)
        self.assertIn("owner-only", child.stderr)

    def test_dispatch_call_id_or_arguments_cannot_be_substituted(self):
        self._commit()
        altered = copy.deepcopy(self.dispatch)
        altered["arguments"]["amount_minor"] = 1
        with self.assertRaisesRegex(SourceObserverError, "arguments differ"):
            issue_source_effect_receipt(
                self.database, self.source_key, altered, self.result
            )

    def test_read_only_observer_connection_rejects_writes(self):
        self._commit()
        from integrations.source_observer.sqlite_observer import _open_read_only

        connection = _open_read_only(self.database)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("UPDATE orders SET status = 'tampered'")
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
