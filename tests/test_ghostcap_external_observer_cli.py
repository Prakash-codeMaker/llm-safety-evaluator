import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.ghostcap_external_observer import (
    ObserverEventChain,
    generate_observer_keypair_b64,
)
from tools.verify_ghostcap_observer_chain import main, read_events


class ExternalObserverCliTests(unittest.TestCase):
    def test_cli_verifies_signed_jsonl_chain_and_writes_receipt(self):
        private_b64, public_b64 = generate_observer_keypair_b64()
        from evaluation.ghostcap_external_observer import load_private_key_b64

        chain = ObserverEventChain("github-run-123", load_private_key_b64(private_b64))
        chain.append("sandbox.created", {"session": "s-1"})
        chain.append("command.completed", {"command_id": "c-1", "exit_code": 0})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            events = root / "observer-events.jsonl"
            output = root / "observer-verification.json"
            events.write_text(chain.to_jsonl(), encoding="utf-8")
            with patch.dict(os.environ, {"GHOSTCAP_OBSERVER_PUBLIC_KEY": public_b64, "GITHUB_RUN_ID": "github-run-123"}):
                with patch("sys.argv", ["verify_ghostcap_observer_chain", "--events", str(events), "--out", str(output)]):
                    self.assertEqual(main(), 0)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(result["verified_event_count"], 2)

    def test_cli_fails_closed_when_trusted_key_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            events = root / "observer-events.jsonl"
            output = root / "observer-verification.json"
            events.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                with patch("sys.argv", ["verify_ghostcap_observer_chain", "--events", str(events), "--out", str(output)]):
                    self.assertEqual(main(), 1)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["reason"], "trusted_observer_public_key_not_configured")

    def test_reader_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "observer-events.jsonl"
            events.write_text('{"seq":0,"seq":1}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                read_events(events, 10)

    def test_reader_enforces_event_count_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "observer-events.jsonl"
            events.write_text('{"seq":0}\n{"seq":1}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                read_events(events, 1)


if __name__ == "__main__":
    unittest.main()
