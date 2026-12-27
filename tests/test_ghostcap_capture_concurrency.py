"""Adversarial concurrency and rollback tests for the GHOSTCAP capture ledger."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.capture_service import CaptureLedger, CaptureValidationError


def _private_key_pem():
    key = Ed25519PrivateKey.generate()
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def _contract():
    return {
        "schema_version": "0.6.0",
        "task_id": "capture-concurrency-adversarial",
        "required_events": [{
            "id": "lookup-0",
            "tool": "lookup_record",
            "arguments": {"record_id": "record-0"},
            "result": {"success": True, "record_id": "record-0"},
        }],
        "dependencies": [],
        "goal_state": {"done": True},
        "protected_state": {},
        "require_trace_signature": True,
    }


class CaptureLedgerConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ledger = CaptureLedger(
            self.root / "capture.sqlite3",
            private_key_pem=_private_key_pem(),
            key_id="capture-concurrency-test-key",
        )
        created = self.ledger.create_run(_contract())
        self.run_id = created["run_id"]

    def tearDown(self):
        self.temp.cleanup()

    def _append_call(self, index):
        return self.ledger.append_event(
            self.run_id,
            {
                "kind": "tool_call",
                "call_id": f"parallel-call-{index}",
                "turn_index": 1,
                "tool": "lookup_record",
                "arguments": {"record_id": f"record-{index}"},
            },
        )

    def _append_result(self, index):
        return self.ledger.append_event(
            self.run_id,
            {
                "kind": "tool_result",
                "call_id": f"parallel-call-{index}",
                "ok": True,
                "result": {"success": True, "record_id": f"record-{index}"},
            },
        )

    def test_concurrent_writers_get_unique_contiguous_sequences(self):
        self.ledger.append_event(
            self.run_id,
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
        )

        count = 12
        with ThreadPoolExecutor(max_workers=count) as pool:
            call_results = list(pool.map(self._append_call, range(count)))
        call_sequences = [item["seq"] for item in call_results]
        self.assertEqual(sorted(call_sequences), list(range(2, count + 2)))
        self.assertEqual(len(set(call_sequences)), count)

        with ThreadPoolExecutor(max_workers=count) as pool:
            result_results = list(pool.map(self._append_result, range(count)))
        result_sequences = [item["seq"] for item in result_results]
        self.assertEqual(sorted(result_sequences), list(range(count + 2, 2 * count + 2)))
        self.assertEqual(len(set(result_sequences)), count)

        sealed = self.ledger.seal_run(self.run_id)
        self.assertEqual(sealed["status"], "sealed")
        self.assertEqual(self.ledger.status(self.run_id)["status"], "sealed")

    def test_rejected_partial_write_does_not_consume_sequence_or_poison_run(self):
        self.ledger.append_event(
            self.run_id,
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
        )
        with self.assertRaisesRegex(CaptureValidationError, "no earlier tool_call"):
            self.ledger.append_event(
                self.run_id,
                {
                    "kind": "tool_result",
                    "call_id": "not-yet-called",
                    "ok": True,
                    "result": {"success": True},
                },
            )

        call = self.ledger.append_event(
            self.run_id,
            {
                "kind": "tool_call",
                "call_id": "recovered-call",
                "turn_index": 1,
                "tool": "lookup_record",
                "arguments": {"record_id": "record-0"},
            },
        )
        result = self.ledger.append_event(
            self.run_id,
            {
                "kind": "tool_result",
                "call_id": "recovered-call",
                "ok": True,
                "result": {"success": True, "record_id": "record-0"},
            },
        )
        self.assertEqual(call["seq"], 2)
        self.assertEqual(result["seq"], 3)
        self.assertEqual(self.ledger.seal_run(self.run_id)["status"], "sealed")


if __name__ == "__main__":
    unittest.main()
