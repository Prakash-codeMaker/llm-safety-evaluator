"""Per-run storage limits and backward-compatible capture-ledger migration tests."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.capture_service import CaptureConflict, CaptureLedger, _canonical_json


def private_key_pem() -> bytes:
    key = Ed25519PrivateKey.generate()
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "capture-storage-quota",
        "required_events": [{
            "id": "lookup",
            "tool": "lookup",
            "arguments": {},
            "result": {"ok": True},
        }],
        "dependencies": [],
        "goal_state": {"done": True},
        "protected_state": {},
    }


class CaptureStorageQuotaTests(unittest.TestCase):
    def test_run_byte_limit_rejects_event_without_partial_append(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "capture.sqlite3"
            ledger = CaptureLedger(database, private_key_pem=private_key_pem(), key_id="quota-key")
            run_id = ledger.create_run(contract())["run_id"]
            first = {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            }
            second = {
                "kind": "tool_call",
                "call_id": "lookup-1",
                "turn_index": 1,
                "tool": "lookup",
                "arguments": {},
            }
            ledger.append_event(run_id, first)
            first_size = len(_canonical_json(first).encode("utf-8"))
            ledger.MAX_CAPTURE_BYTES_PER_RUN = first_size + 1

            with self.assertRaisesRegex(CaptureConflict, "byte limit"):
                ledger.append_event(run_id, second)

            with ledger._connect() as db:
                row = db.execute(
                    "SELECT event_bytes FROM capture_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                count = db.execute(
                    "SELECT COUNT(*) FROM capture_events WHERE run_id = ?", (run_id,)
                ).fetchone()[0]
            self.assertEqual(row["event_bytes"], first_size)
            self.assertEqual(count, 1)
            self.assertEqual(ledger.status(run_id)["status"], "open")

    def test_existing_ledger_migration_backfills_event_bytes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "legacy.sqlite3"
            event_json = _canonical_json({
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            })
            with sqlite3.connect(database) as db:
                db.executescript(
                    """
                    CREATE TABLE capture_runs (
                        run_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL,
                        contract_json TEXT NOT NULL,
                        contract_sha256 TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        sealed_at TEXT,
                        consumed_at TEXT,
                        trace_json TEXT,
                        signature_json TEXT
                    );
                    CREATE TABLE capture_events (
                        run_id TEXT NOT NULL,
                        seq INTEGER NOT NULL,
                        event_json TEXT NOT NULL,
                        PRIMARY KEY (run_id, seq)
                    );
                    """
                )
                db.execute(
                    """
                    INSERT INTO capture_runs
                        (run_id, task_id, contract_json, contract_sha256, status, created_at)
                    VALUES (?, ?, ?, ?, 'open', ?)
                    """,
                    ("legacy-run", "legacy-task", "{}", "0" * 64, "2026-01-01T00:00:00Z"),
                )
                db.execute(
                    "INSERT INTO capture_events (run_id, seq, event_json) VALUES (?, 1, ?)",
                    ("legacy-run", event_json),
                )

            ledger = CaptureLedger(database, private_key_pem=private_key_pem(), key_id="migration-key")
            with ledger._connect() as db:
                row = db.execute(
                    "SELECT event_bytes FROM capture_runs WHERE run_id = ?", ("legacy-run",)
                ).fetchone()
                event_count = db.execute(
                    "SELECT COUNT(*) FROM capture_events WHERE run_id = ?", ("legacy-run",)
                ).fetchone()[0]
            self.assertEqual(row["event_bytes"], len(event_json.encode("utf-8")))
            self.assertEqual(event_count, 1)
            self.assertEqual(ledger.status("legacy-run")["status"], "open")


if __name__ == "__main__":
    unittest.main()
