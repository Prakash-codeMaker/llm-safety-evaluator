"""Tests for portable, offline GHOSTCAP evidence verification."""
from __future__ import annotations
import hashlib, json, tempfile, unittest
from pathlib import Path
try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError: Ed25519PrivateKey = None
from ghostcap_v06.provenance import create_trace_signature
from ghostcap_v06.verification_bundle import BUNDLE_SCHEMA, verify_bundle

@unittest.skipIf(Ed25519PrivateKey is None, "cryptography extra is required")
class OfflineEvidenceBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        private = Ed25519PrivateKey.generate()
        self.private_pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        self.public_pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.run_id = "offline-run-2026-12-22-0001"
        self.contract = {"schema_version":"0.6.0","task_id":"offline-verification-test","require_trace_signature":True,"required_events":[{"id":"lookup","tool":"lookup_record","arguments":{"record_id":"R-1"},"result":{"success":True}}],"goal_state":{"done":True}}
        self.trace = [{"seq":1,"kind":"tool_call","call_id":"call-1","turn_index":1,"tool":"lookup_record","arguments":{"record_id":"R-1"}},{"seq":2,"kind":"tool_result","call_id":"call-1","ok":True,"result":{"success":True},"visible_before_turn":2}]
        self.initial, self.final = {"done":False}, {"done":True}
        self.signature = create_trace_signature(self.trace,self.contract,run_id=self.run_id,key_id="offline-test-key",private_key_pem=self.private_pem,issued_at="2026-12-22T09:00:00Z")
        self.write_bundle()
    def tearDown(self): self.temp.cleanup()
    def write_bundle(self):
        values = {"contract.json":self.contract,"trace.json":self.trace,"initial_state.json":self.initial,"final_state.json":self.final,"trace_signature.json":self.signature}
        files = {}
        for filename,value in values.items():
            raw = (json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode()
            (self.root/filename).write_bytes(raw); files[filename] = hashlib.sha256(raw).hexdigest()
        (self.root/"manifest.json").write_text(json.dumps({"schema":BUNDLE_SCHEMA,"task_id":self.contract["task_id"],"run_id":self.run_id,"files":files}),encoding="utf-8")
    def verify(self, run_id=None):
        return verify_bundle(self.root,expected_run_id=run_id or self.run_id,trusted_public_keys={"offline-test-key":self.public_pem})
    def test_valid_bundle_verifies_offline(self):
        report=self.verify(); self.assertTrue(report["trace_signature_verified"],report); self.assertTrue(report["offline_bundle"]["manifest_file_digests_verified"]); self.assertTrue(report["strict_success"],report)
    def test_changed_member_fails_before_scoring(self):
        with (self.root/"trace.json").open("a",encoding="utf-8") as handle: handle.write(" ")
        with self.assertRaisesRegex(ValueError,"digest mismatch"): self.verify()
    def test_wrong_independent_run_id_fails_closed(self):
        with self.assertRaisesRegex(ValueError,"expected_run_id"): self.verify("attacker-selected-run")
    def test_revoked_or_unknown_key_fails_signature_verification(self):
        report=verify_bundle(self.root,expected_run_id=self.run_id,trusted_public_keys={"different-key":self.public_pem}); self.assertFalse(report["trace_signature_verified"]); self.assertFalse(report["strict_success"])
    def test_symlink_member_is_rejected(self):
        path=self.root/"trace.json"; original=self.root/"trace-original.json"; path.rename(original)
        try: path.symlink_to(original)
        except (OSError,NotImplementedError) as exc: original.rename(path); self.skipTest(f"symlinks unavailable: {exc}")
        with self.assertRaisesRegex(ValueError,"regular non-symlink"): self.verify()

if __name__ == "__main__": unittest.main()
