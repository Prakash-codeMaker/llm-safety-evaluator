"""Tests for the wallet-independent eval-pool signing-request builder."""
from __future__ import annotations

import hashlib
import unittest

from tools.prepare_mission10_evalpool_upload import build_signing_request


class EvalpoolSigningRequestTests(unittest.TestCase):
    def test_message_binds_exact_body_hash_intent_nonce_and_chain(self):
        body = b'{"prompt":"x","truth":"y","chosen":"y","rejected":"z"}\n'
        result = build_signing_request(
            body,
            "0x0000000000000000000000000000000000000001",
            "a" * 32,
        )
        digest = hashlib.sha256(body).hexdigest()
        self.assertEqual(result["body_sha256"], digest)
        self.assertEqual(
            result["message_to_sign_with_personal_sign"],
            "\n".join((
                "Telegraph eval-pool submission v1",
                "intent_id: TASK_EXECUTION_QUALITY_GENERAL",
                f"body_sha256: {digest}",
                f"nonce: {'a' * 32}",
                "chain_id: 11155111",
            )),
        )
        self.assertFalse(result["upload_performed"])
        self.assertFalse(result["private_key_used"])

    def test_requires_valid_ethereum_address(self):
        with self.assertRaises(ValueError):
            build_signing_request(b"{}\n", "not-an-address", "a" * 32)

    def test_requires_valid_nonce_length(self):
        with self.assertRaises(ValueError):
            build_signing_request(b"{}\n", "0x0000000000000000000000000000000000000001", "short")

    def test_rejects_non_jsonl_body_without_trailing_newline(self):
        with self.assertRaises(ValueError):
            build_signing_request(b"{}", "0x0000000000000000000000000000000000000001", "a" * 32)


if __name__ == "__main__":
    unittest.main()
