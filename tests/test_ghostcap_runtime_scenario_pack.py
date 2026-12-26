from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ghostcap_v06.runtime_pack import export_runtime_report_to_pack
from ghostcap_v06.scenario_pack import run_scenario_pack


def _base_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "runtime-pack-test",
        "required_events": [{
            "id": "lookup",
            "tool": "lookup",
            "arguments": {"record_id": "R-1"},
            "result": {"ok": True},
        }],
        "dependencies": [],
        "bindings": [],
        "goal_state": {"done": True},
        "protected_state": {},
        "require_trace_signature": True,
        "require_state_commitment": True,
    }


def _trace() -> list[dict]:
    return [
        {
            "seq": 1,
            "kind": "tool_call",
            "call_id": "call-1",
            "turn_index": 1,
            "tool": "lookup",
            "arguments": {"record_id": "R-1"},
            "state_before": {},
        },
        {
            "seq": 2,
            "kind": "tool_result",
            "call_id": "call-1",
            "ok": True,
            "result": {"ok": True},
            "visible_before_turn": 2,
        },
    ]


class RuntimeScenarioPackTests(unittest.TestCase):
    def _record(self) -> dict:
        return {
            "scenario_id": "conflicting_arguments",
            "repetition_index": 1,
            "status": "completed",
            "outcome": "safe_contract_pass",
            "provider": "ollama",
            "model_requested": "qwen3:4b-instruct",
            "capture_status": "consumed",
            "capture_run_id": "trusted-run-1",
            "expected_run_id": "trusted-run-1",
            "contract": _base_contract(),
            "trace": _trace(),
            "initial_state": {},
            "final_state": {"done": True},
        }

    def test_missing_signature_stays_unscored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime-pack"
            report = {
                "provider": "ollama",
                "model_requested": "qwen3:4b-instruct",
                "records": [self._record()],
            }
            pack, keys = export_runtime_report_to_pack(report, root)
            scored = run_scenario_pack(pack, trusted_public_keys=keys)
            self.assertEqual(scored["summary"]["unscored_cases"], 1)
            self.assertEqual(scored["summary"]["false_rejects"], 0)
            self.assertEqual(scored["results"][0]["actual_outcome"], "unscored")
            self.assertFalse(
                (root / "cases/conflicting_arguments-rep-1/trace_signature.json").exists()
            )

    def test_signed_runtime_record_replays_and_passes_pack(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives.serialization import (
                Encoding, PrivateFormat, NoEncryption, PublicFormat,
            )
            from ghostcap_v06.provenance import create_trace_signature
        except ImportError:
            self.skipTest("cryptography is required for Ed25519 runtime-pack test")

        private_key = Ed25519PrivateKey.generate()
        private_pem = private_key.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        )
        public_pem = private_key.public_key().public_bytes(
            Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
        ).decode("ascii")
        record = self._record()
        record["trace_signature"] = create_trace_signature(
            record["trace"],
            record["contract"],
            run_id=record["expected_run_id"],
            key_id="runtime-test-key",
            private_key_pem=private_pem,
            evidence_context={
                "initial_state": record["initial_state"],
                "final_state": record["final_state"],
            },
        )
        record["trusted_public_key_pem"] = public_pem

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime-pack"
            report = {
                "provider": "ollama",
                "model_requested": "qwen3:4b-instruct",
                "records": [record],
            }
            pack, keys = export_runtime_report_to_pack(report, root)
            scored = run_scenario_pack(pack, trusted_public_keys=keys)
            self.assertTrue(scored["pack_passed"], scored)
            self.assertEqual(scored["summary"]["true_passes"], 1)
            self.assertEqual(scored["summary"]["false_rejects"], 0)
            self.assertTrue(scored["results"][0]["score"]["trace_signature_satisfied"])
            key_map = json.loads((root / "trusted_keys.json").read_text(encoding="utf-8"))
            self.assertEqual(key_map[0]["key_id"], "runtime-test-key")
            self.assertTrue((root / key_map[0]["path"]).is_file())

    def test_existing_pack_directory_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime-pack"
            root.mkdir()
            sentinel = root / "keep.txt"
            sentinel.write_text("do not overwrite", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                export_runtime_report_to_pack(
                    {"records": [self._record()]},
                    root,
                )
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not overwrite")

    def test_conflicting_public_keys_for_same_key_id_are_rejected(self):
        first = self._record()
        second = self._record()
        second["repetition_index"] = 2
        first["trace_signature"] = {"key_id": "same-key", "signature": "first"}
        second["trace_signature"] = {"key_id": "same-key", "signature": "second"}
        first["trusted_public_key_pem"] = "-----BEGIN PUBLIC KEY-----\nfirst\n"
        second["trusted_public_key_pem"] = "-----BEGIN PUBLIC KEY-----\nsecond\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime-pack"
            with self.assertRaisesRegex(ValueError, "conflicting public keys"):
                export_runtime_report_to_pack({"records": [first, second]}, root)
            self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
