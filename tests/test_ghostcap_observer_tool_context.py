"""Tests for observer-only protected tool context injection."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverJournal,
    ObserverToolContext,
    ObserverValidationError,
)


def private_key_pem():
    private = Ed25519PrivateKey.generate()
    return private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


class ObserverToolContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.journal = ObserverJournal(
            self.root / "observer.sqlite3",
            private_key_pem=private_key_pem(),
            observer_id="observer-context-test",
            key_id="observer-context-key-1",
        )
        self.nonce = "observer-context-nonce-" + ("n" * 40)
        self.run_id = "observer-context-run"

    def tearDown(self):
        self.temp.cleanup()

    def test_gateway_injects_context_from_observer_allocated_identity(self):
        observed = []

        def protected_lookup(record_id: str, *, observer_context: ObserverToolContext):
            observed.append(observer_context)
            return {
                "record_id": record_id,
                "run_id": observer_context.run_id,
                "call_id": observer_context.producer_call_id,
            }

        gateway = LocalPythonToolGateway(
            self.journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={"lookup": protected_lookup},
        )
        result = gateway.invoke("sdk-call-77", "lookup", {"record_id": "R-17"})
        self.assertEqual(
            result,
            {
                "record_id": "R-17",
                "run_id": self.run_id,
                "call_id": "sdk-call-77",
            },
        )
        self.assertEqual(len(observed), 1)
        self.assertIsInstance(observed[0], ObserverToolContext)
        self.assertEqual(observed[0].run_id, self.run_id)
        self.assertEqual(observed[0].producer_call_id, "sdk-call-77")
        self.assertEqual(observed[0].tool_name, "lookup")
        self.assertTrue(observed[0].observer_call_id)

        records = gateway.evidence_records()
        dispatch = next(item for item in records if item["kind"] == "dispatch")
        self.assertEqual(dispatch["producer_call_id"], observed[0].producer_call_id)
        self.assertEqual(dispatch["observer_call_id"], observed[0].observer_call_id)
        gateway.close()

    def test_producer_cannot_supply_or_override_observer_context(self):
        called = []

        def protected_lookup(record_id: str, *, observer_context: ObserverToolContext):
            called.append(observer_context)
            return {"record_id": record_id}

        gateway = LocalPythonToolGateway(
            self.journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={"lookup": protected_lookup},
        )
        with self.assertRaisesRegex(ObserverValidationError, "reserved"):
            gateway.invoke(
                "sdk-call-78",
                "lookup",
                {
                    "record_id": "R-17",
                    "observer_context": {
                        "run_id": "attacker-run",
                        "producer_call_id": "attacker-call",
                    },
                },
            )
        self.assertEqual(called, [])
        self.assertEqual(
            [item["kind"] for item in gateway.evidence_records()],
            ["session_start"],
        )
        gateway.close()

    def test_observer_context_parameter_must_be_keyword_only(self):
        def unsafe_tool(record_id: str, observer_context: ObserverToolContext):
            return {"record_id": record_id}

        with self.assertRaisesRegex(ObserverValidationError, "keyword-only"):
            LocalPythonToolGateway(
                self.journal,
                run_id=self.run_id,
                observer_nonce=self.nonce,
                tools={"lookup": unsafe_tool},
            )


if __name__ == "__main__":
    unittest.main()
