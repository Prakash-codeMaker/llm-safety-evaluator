"""Persistence and integrity tests for the SQLite-backed reference gateway."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from integrations.openai_agents_sdk_reference.sqlite_store import SQLiteEvidenceStore


class SQLiteEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="ghostcap-sqlite-")
        self.db_path = Path(self.temp_dir.name) / "evidence.sqlite3"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_records_and_state_survive_store_recreation(self):
        first = SQLiteEvidenceStore(self.db_path)
        run_id = "persistent-reference-run"

        first.record_model_request(
            {
                "run_id": run_id,
                "request_id": "request-1",
                "turn_index": 1,
                "payload": {"input": [], "streamed": False},
                "script_profile": "final_only",
            }
        )
        first.prepare_tool(
            {
                "run_id": run_id,
                "call_id": "call-create-1",
                "tool": "create_case",
                "arguments": {"case_id": "CASE-002", "title": "Persisted case"},
            }
        )
        first.execute_tool({"run_id": run_id, "call_id": "call-create-1"})

        # A new store object represents a gateway process reopening the same DB.
        reopened = SQLiteEvidenceStore(self.db_path)
        evidence = reopened.evidence(run_id)

        self.assertEqual(len(evidence["model_requests"]), 1)
        self.assertEqual(len(evidence["model_responses"]), 1)
        self.assertEqual(len(evidence["tool_dispatches"]), 1)
        self.assertEqual(len(evidence["tool_results"]), 1)
        self.assertEqual(
            evidence["state"]["cases"]["CASE-002"],
            {"title": "Persisted case", "status": "open"},
        )
        self.assertEqual(evidence["state"]["quota_remaining"], 2)
        self.assertTrue(evidence["audit_integrity"]["valid"], evidence["audit_integrity"])
        self.assertEqual(evidence["audit_integrity"]["event_count"], 4)
        self.assertEqual(evidence["audit_integrity"]["state_snapshot_count"], 2)
        self.assertEqual(
            [item["sequence"] for item in evidence["audit_log"]],
            [1, 2, 3, 4],
        )

    def test_audit_and_state_history_reject_updates_and_deletes(self):
        store = SQLiteEvidenceStore(self.db_path)
        store.record_model_request(
            {
                "run_id": "append-only-run",
                "request_id": "request-1",
                "turn_index": 1,
                "payload": {"input": []},
                "script_profile": "final_only",
            }
        )

        connection = sqlite3.connect(self.db_path)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE audit_events SET record_json = '{}' WHERE run_id = ?",
                    ("append-only-run",),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "DELETE FROM audit_events WHERE run_id = ?",
                    ("append-only-run",),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE state_snapshots SET state_json = '{}' WHERE run_id = ?",
                    ("append-only-run",),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "DELETE FROM state_snapshots WHERE run_id = ?",
                    ("append-only-run",),
                )
        finally:
            connection.close()

    def test_recomputed_or_modified_database_record_is_reported_as_invalid(self):
        store = SQLiteEvidenceStore(self.db_path)
        store.record_model_request(
            {
                "run_id": "tamper-run",
                "request_id": "request-1",
                "turn_index": 1,
                "payload": {"input": []},
                "script_profile": "final_only",
            }
        )

        # Simulate a database administrator who can alter the SQLite schema.
        # The API must detect a record change whose original digest is retained.
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute("DROP TRIGGER audit_events_no_update")
            connection.execute(
                "UPDATE audit_events SET record_json = '{}' WHERE run_id = ?",
                ("tamper-run",),
            )
            connection.commit()
        finally:
            connection.close()

        result = SQLiteEvidenceStore(self.db_path).evidence("tamper-run")
        self.assertFalse(result["audit_integrity"]["valid"])
        self.assertTrue(
            any("digest mismatch" in item for item in result["audit_integrity"]["errors"]),
            result["audit_integrity"],
        )


if __name__ == "__main__":
    unittest.main()
