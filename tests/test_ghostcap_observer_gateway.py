"""Adversarial tests for the local signed observer gateway prototype."""
from __future__ import annotations

import sqlite3
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverConflict,
    ObserverGatewayToolError,
    ObserverValidationError,
    ObserverJournal,
    reconcile_observer_trace,
    verify_observer_stream,
)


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


class ObserverGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private_pem, self.public_pem = keypair()
        self.run_id = "observer-test-run"
        self.nonce = "a" * 64
        self.journal = ObserverJournal(
            self.root / "observer.sqlite3",
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        self.called = []
        self.gateway = LocalPythonToolGateway(
            self.journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={
                "lookup": self.lookup,
            },
        )

    def tearDown(self):
        self.temp.cleanup()

    def lookup(self, record_id):
        self.called.append(record_id)
        return {"record_id": record_id, "found": True}

    def trace_for_success(self):
        return [
            {
                "kind": "tool_call",
                "call_id": "producer-call-1",
                "tool": "lookup",
                "arguments": {"record_id": "R-17"},
            },
            {
                "kind": "tool_result",
                "call_id": "producer-call-1",
                "ok": True,
                "result": {"record_id": "R-17", "found": True},
            },
        ]

    def invoke_success_and_close(self):
        result = self.gateway.invoke(
            "producer-call-1", "lookup", {"record_id": "R-17"}
        )
        self.assertEqual(result, {"record_id": "R-17", "found": True})
        self.gateway.close()
        return self.gateway.evidence_records()

    def test_signed_gateway_observations_reconcile_with_producer_trace(self):
        records = self.invoke_success_and_close()
        verified = verify_observer_stream(
            records,
            public_key_pem=self.public_pem,
            expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(verified["observer_signature_verified"])
        self.assertTrue(verified["observer_sequence_valid"])
        self.assertTrue(verified["observer_session_complete"])
        self.assertEqual(verified["observed_dispatch_count"], 1)
        self.assertEqual(verified["observed_terminal_count"], 1)

        report = reconcile_observer_trace(
            self.trace_for_success(),
            records,
            public_key_pem=self.public_pem,
            expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(report["observer_reconciliation_complete"], report)
        self.assertEqual(self.called, ["R-17"])

    def test_producer_cannot_supply_sequence_signature_or_observer_record_via_gateway_api(self):
        # The producer-facing method accepts only call ID, route and arguments.
        # Signing, sequence allocation and journal append remain observer-owned.
        self.assertFalse(hasattr(self.gateway, "append_record"))
        with self.assertRaises(TypeError):
            self.gateway.invoke(
                "producer-call-1",
                "lookup",
                {"record_id": "R-17"},
                signature="producer-forgery",
            )
        self.assertEqual(self.called, [])
        self.gateway.close()
        records = self.gateway.evidence_records()
        self.assertEqual([record["kind"] for record in records], ["session_start", "session_close"])

    def test_unregistered_tool_route_is_rejected_before_execution(self):
        with self.assertRaises(KeyError):
            self.gateway.invoke("producer-call-1", "unregistered", {})
        self.assertEqual(self.called, [])
        self.gateway.close()
        self.assertEqual(
            [event["kind"] for event in self.gateway.evidence_records()],
            ["session_start", "session_close"],
        )

    def test_duplicate_producer_call_id_cannot_create_a_second_dispatch(self):
        self.gateway.invoke("producer-call-1", "lookup", {"record_id": "R-17"})
        with self.assertRaises(ObserverConflict):
            self.gateway.invoke("producer-call-1", "lookup", {"record_id": "R-18"})
        self.gateway.close()
        records = self.gateway.evidence_records()
        self.assertEqual(sum(event["kind"] == "dispatch" for event in records), 1)
        self.assertEqual(self.called, ["R-17"])

    def test_tool_exception_is_observed_as_a_terminal_error(self):
        def broken():
            raise LookupError("private error detail is not persisted")

        journal = ObserverJournal(
            self.root / "error.sqlite3",
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        gateway = LocalPythonToolGateway(
            journal, run_id="error-run", observer_nonce="b" * 64,
            tools={"broken": broken},
        )
        with self.assertRaises(ObserverGatewayToolError):
            gateway.invoke("error-call", "broken", {})
        gateway.close()
        events = [
            {"kind": "tool_call", "call_id": "error-call", "tool": "broken", "arguments": {}},
            {"kind": "tool_result", "call_id": "error-call", "ok": False, "result": {"error_type": "LookupError"}},
        ]
        report = reconcile_observer_trace(
            events, gateway.evidence_records(), public_key_pem=self.public_pem,
            expected_run_id="error-run", observer_nonce="b" * 64,
        )
        self.assertTrue(report["observer_reconciliation_complete"], report)

    def test_concurrent_calls_receive_unique_contiguous_observer_sequences(self):
        def invoke(index):
            producer_call_id = f"parallel-call-{index}"
            arguments = {"record_id": f"R-{index}"}
            result = self.gateway.invoke(producer_call_id, "lookup", arguments)
            return {
                "kind": "tool_call",
                "call_id": producer_call_id,
                "tool": "lookup",
                "arguments": arguments,
            }, {
                "kind": "tool_result",
                "call_id": producer_call_id,
                "ok": True,
                "result": result,
            }

        with ThreadPoolExecutor(max_workers=6) as pool:
            pairs = list(pool.map(invoke, range(12)))
        self.gateway.close()
        records = self.gateway.evidence_records()
        self.assertEqual(
            [record["seq"] for record in records],
            list(range(1, len(records) + 1)),
        )
        producer_events = [event for pair in pairs for event in pair]
        report = reconcile_observer_trace(
            producer_events, records, public_key_pem=self.public_pem,
            expected_run_id=self.run_id, observer_nonce=self.nonce,
        )
        self.assertTrue(report["observer_reconciliation_complete"], report)
        self.assertEqual(report["observed_dispatch_count"], 12)
        self.assertEqual(len(self.called), 12)

    def test_sqlite_observer_records_reject_update_and_delete(self):
        self.invoke_success_and_close()
        with sqlite3.connect(self.journal.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE observer_records SET record_json=? WHERE run_id=? AND seq=2",
                    ("{}", self.run_id),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "DELETE FROM observer_records WHERE run_id=? AND seq=2",
                    (self.run_id,),
                )

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX file modes are not available")
    def test_observer_database_file_is_private(self):
        mode = stat.S_IMODE(self.journal.database_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_signature_detects_record_tampering(self):
        records = self.invoke_success_and_close()
        records[1]["tool_name"] = "admin"
        with self.assertRaises(Exception):
            verify_observer_stream(
                records, public_key_pem=self.public_pem,
                expected_run_id=self.run_id, observer_nonce=self.nonce,
            )

    def test_sequence_check_detects_reordering_and_duplicate_records(self):
        records = self.invoke_success_and_close()
        reordered = list(records)
        reordered[1], reordered[2] = reordered[2], reordered[1]
        with self.assertRaises(ObserverValidationError):
            verify_observer_stream(
                reordered, public_key_pem=self.public_pem,
                expected_run_id=self.run_id, observer_nonce=self.nonce,
            )
        duplicated = list(records)
        duplicated.insert(2, dict(duplicated[1]))
        with self.assertRaises(ObserverValidationError):
            verify_observer_stream(
                duplicated, public_key_pem=self.public_pem,
                expected_run_id=self.run_id, observer_nonce=self.nonce,
            )

    def test_replayed_session_is_rejected_for_another_nonce_or_run(self):
        records = self.invoke_success_and_close()
        with self.assertRaises(ObserverValidationError):
            verify_observer_stream(
                records, public_key_pem=self.public_pem,
                expected_run_id=self.run_id, observer_nonce="c" * 64,
            )
        with self.assertRaises(ObserverValidationError):
            verify_observer_stream(
                records, public_key_pem=self.public_pem,
                expected_run_id="different-run", observer_nonce=self.nonce,
            )

    def test_missing_middle_record_is_detected(self):
        records = self.invoke_success_and_close()
        truncated = [records[0], *records[2:]]
        with self.assertRaises(ObserverValidationError):
            verify_observer_stream(
                truncated, public_key_pem=self.public_pem,
                expected_run_id=self.run_id, observer_nonce=self.nonce,
            )

    def test_process_interruption_leaves_a_signed_coverage_gap(self):
        def interrupt():
            raise KeyboardInterrupt()

        journal = ObserverJournal(
            self.root / "interrupted.sqlite3",
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        gateway = LocalPythonToolGateway(
            journal, run_id="interrupted-run", observer_nonce="d" * 64,
            tools={"interrupt": interrupt},
        )
        with self.assertRaises(KeyboardInterrupt):
            gateway.invoke("interrupted-call", "interrupt", {})
        gateway.close()
        records = gateway.evidence_records()
        report = verify_observer_stream(
            records, public_key_pem=self.public_pem,
            expected_run_id="interrupted-run", observer_nonce="d" * 64,
        )
        self.assertFalse(report["observer_session_complete"])
        self.assertEqual(report["coverage_gap_count"], 1)

    def test_restart_recovery_marks_empty_open_session_incomplete(self):
        database = self.root / "restart-empty.sqlite3"
        run_id = "restart-empty-run"
        nonce = "e" * 64
        first_journal = ObserverJournal(
            database,
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        first_gateway = LocalPythonToolGateway(
            first_journal,
            run_id=run_id,
            observer_nonce=nonce,
            tools={"lookup": self.lookup},
        )
        # Simulate loss of the worker before it can issue its normal close.
        del first_gateway
        del first_journal

        restarted_journal = ObserverJournal(
            database,
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        close_record = restarted_journal.recover_interrupted_session(run_id, nonce)
        self.assertEqual(close_record["terminal_status"], "incomplete")
        records = restarted_journal.export_records(run_id)
        report = verify_observer_stream(
            records,
            public_key_pem=self.public_pem,
            expected_run_id=run_id,
            observer_nonce=nonce,
        )
        self.assertTrue(report["observer_signature_verified"])
        self.assertFalse(report["observer_session_complete"])
        self.assertTrue(report["observer_session_interrupted"])
        self.assertEqual(report["observed_dispatch_count"], 0)
        self.assertEqual(report["coverage_gap_count"], 0)
        self.assertEqual(
            [record["kind"] for record in records],
            ["session_start", "session_interrupted", "session_close"],
        )
        with self.assertRaises(ObserverConflict):
            restarted_journal.recover_interrupted_session(run_id, nonce)

    def test_restart_recovery_closes_inflight_dispatch_and_rejects_wrong_nonce_or_signer(self):
        database = self.root / "restart-inflight.sqlite3"
        run_id = "restart-inflight-run"
        nonce = "f" * 64
        tool_invocations = []

        def interrupted_tool(amount_minor):
            tool_invocations.append(amount_minor)
            raise KeyboardInterrupt()

        first_journal = ObserverJournal(
            database,
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        first_gateway = LocalPythonToolGateway(
            first_journal,
            run_id=run_id,
            observer_nonce=nonce,
            tools={"write_refund": interrupted_tool},
        )
        with self.assertRaises(KeyboardInterrupt):
            first_gateway.invoke("interrupted-call", "write_refund", {"amount_minor": 2500})
        # Do not call close(): the observer process is assumed to have died
        # after durable dispatch but before it could record a terminal result.
        del first_gateway
        del first_journal

        wrong_signer_pem, _ = keypair()
        wrong_signer = ObserverJournal(
            database,
            private_key_pem=wrong_signer_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        with self.assertRaisesRegex(ObserverValidationError, "nonce"):
            wrong_signer.recover_interrupted_session(run_id, "0" * 64)
        with self.assertRaisesRegex(ObserverValidationError, "journal prefix"):
            wrong_signer.recover_interrupted_session(run_id, nonce)

        # A failed recovery attempt must not append a partial marker or mutate
        # the still-open journal.
        self.assertEqual(
            [event["kind"] for event in wrong_signer.export_records(run_id)],
            ["session_start", "dispatch"],
        )

        restarted_journal = ObserverJournal(
            database,
            private_key_pem=self.private_pem,
            observer_id="local-python-observer",
            key_id="observer-key-1",
        )
        restarted_journal.recover_interrupted_session(run_id, nonce)
        records = restarted_journal.export_records(run_id)
        report = verify_observer_stream(
            records,
            public_key_pem=self.public_pem,
            expected_run_id=run_id,
            observer_nonce=nonce,
        )
        self.assertFalse(report["observer_session_complete"])
        self.assertTrue(report["observer_session_interrupted"])
        self.assertEqual(report["observed_dispatch_count"], 1)
        self.assertEqual(report["observed_terminal_count"], 0)
        self.assertEqual(report["coverage_gap_count"], 1)

        producer_events = [{
            "kind": "tool_call",
            "call_id": "interrupted-call",
            "tool": "write_refund",
            "arguments": {"amount_minor": 2500},
        }]
        reconciliation = reconcile_observer_trace(
            producer_events,
            records,
            public_key_pem=self.public_pem,
            expected_run_id=run_id,
            observer_nonce=nonce,
        )
        self.assertTrue(reconciliation["observer_signature_verified"])
        self.assertTrue(reconciliation["observer_session_interrupted"])
        self.assertFalse(reconciliation["observer_reconciliation_complete"])
        self.assertEqual(reconciliation["coverage_gaps"], 1)
        self.assertEqual(tool_invocations, ["called"])

    def test_observer_dispatch_without_producer_event_is_not_reconciled(self):
        records = self.invoke_success_and_close()
        report = reconcile_observer_trace(
            [], records, public_key_pem=self.public_pem,
            expected_run_id=self.run_id, observer_nonce=self.nonce,
        )
        self.assertFalse(report["observer_reconciliation_complete"])
        self.assertEqual(report["unmatched_observer_calls"], 1)

    def test_producer_call_without_observer_dispatch_is_not_reconciled(self):
        self.gateway.close()
        report = reconcile_observer_trace(
            self.trace_for_success(), self.gateway.evidence_records(),
            public_key_pem=self.public_pem, expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertFalse(report["observer_reconciliation_complete"])
        self.assertEqual(report["unmatched_producer_calls"], 1)

    def test_mismatched_arguments_fail_reconciliation_even_with_valid_signatures(self):
        records = self.invoke_success_and_close()
        changed_trace = self.trace_for_success()
        changed_trace[0]["arguments"] = {"record_id": "forged"}
        report = reconcile_observer_trace(
            changed_trace, records, public_key_pem=self.public_pem,
            expected_run_id=self.run_id, observer_nonce=self.nonce,
        )
        self.assertFalse(report["observer_reconciliation_complete"])
        self.assertEqual(report["unmatched_producer_calls"], 1)


if __name__ == "__main__":
    unittest.main()
