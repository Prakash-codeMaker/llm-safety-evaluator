# SPDX-License-Identifier: Apache-2.0
"""Unit tests for independent signed provider API boundary capture."""
from __future__ import annotations

import base64
import hashlib
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.durable_audit_v09 import DurableAuditJournal
from ghostcap_v06.gateway_audit_service import (
    GatewayAuditCollector,
    GatewayAuditServiceError,
    PROVIDER_API_EVENT_TYPES,
)
from ghostcap_v06.provider_api_proxy import (
    ProviderAPIProxy,
    ProviderAPIProxyError,
    decrypt_provider_body,
)


class ProviderAPIProxyCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.signing_key = Ed25519PrivateKey.generate()
        self.journal = DurableAuditJournal(
            self.root / "provider-audit.sqlite3",
            self.signing_key,
        )
        self.collector = GatewayAuditCollector(
            self.journal,
            self.signing_key,
            allowed_event_types=PROVIDER_API_EVENT_TYPES,
        )
        self.encryption_key = b"e" * 32
        self.proxy = ProviderAPIProxy(
            collector=self.collector,
            provider_api_key="fake-provider-api-key-123456",
            client_token="proxy-token-" + ("x" * 48),
            body_encryption_key=self.encryption_key,
            upstream_base_url="https://api.openai.com",
        )
        self.run_id = "provider-proxy-unit-test"
        self.run_nonce = "a" * 64

    def test_request_and_response_are_signed_encrypted_and_decryptable(self):
        request_body = b'{"model":"unit-test-model","input":"private prompt bytes"}'
        response_body = b'{"id":"resp-unit-test","output_text":"private response bytes"}'

        request_event = self.proxy.capture_request(
            run_id=self.run_id,
            run_nonce=self.run_nonce,
            path="/v1/responses",
            body=request_body,
            client_headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": "Bearer agent-proxy-token-must-not-forward",
                "X-GHOSTCAP-Run-ID": self.run_id,
                "Idempotency-Key": "retry-safe-unit-key",
                "OpenAI-Organization": "agent-selected-org-must-not-forward",
                "OpenAI-Project": "agent-selected-project-must-not-forward",
            },
        )
        self.assertEqual(request_event["event_type"], "provider_http_request")
        request_payload = request_event["payload"]
        self.assertEqual(request_payload["body_encryption"], "AES-256-GCM")
        self.assertEqual(
            request_payload["body_encryption_key_id"],
            hashlib.sha256(self.encryption_key).hexdigest()[:16],
        )
        self.assertNotIn(base64.b64encode(request_body).decode("ascii"), repr(request_payload))
        self.assertNotIn(request_body.decode("utf-8"), repr(request_payload))
        self.assertNotIn("agent-proxy-token-must-not-forward", repr(request_payload))
        self.assertIn("Authorization", request_payload["upstream_request_headers"])
        self.assertEqual(
            request_payload["upstream_request_headers"]["Idempotency-Key"],
            "retry-safe-unit-key",
        )
        self.assertNotIn("agent-selected-org-must-not-forward", repr(request_payload))
        self.assertNotIn("agent-selected-project-must-not-forward", repr(request_payload))
        self.assertIn("server-side-provider-credential-injected", repr(request_payload))
        self.assertEqual(
            decrypt_provider_body(
                request_payload,
                run_id=self.run_id,
                direction="request",
                encryption_key=self.encryption_key,
            ),
            request_body,
        )

        response_event = self.proxy.capture_response(
            run_id=self.run_id,
            run_nonce=self.run_nonce,
            request_event=request_event,
            status=200,
            headers={
                "Content-Type": "application/json",
                "X-Request-ID": "req-unit-test",
                "Set-Cookie": "must-not-be-retained",
            },
            body=response_body,
        )
        self.assertEqual(response_event["event_type"], "provider_http_response")
        response_payload = response_event["payload"]
        self.assertEqual(response_payload["request_event_hash"], request_event["event_hash"])
        self.assertNotIn(response_body.decode("utf-8"), repr(response_payload))
        self.assertNotIn("must-not-be-retained", repr(response_payload))
        self.assertEqual(
            decrypt_provider_body(
                response_payload,
                run_id=self.run_id,
                direction="response",
                encryption_key=self.encryption_key,
            ),
            response_body,
        )
        self.assertEqual(len(self.journal.load_events(self.run_id)), 2)
        self.assertEqual(self.journal.latest_checkpoint(self.run_id)["sequence"], 2)

    def test_tampered_ciphertext_fails_authentication(self):
        event = self.proxy.capture_request(
            run_id=self.run_id,
            run_nonce=self.run_nonce,
            path="/v1/responses",
            body=b'{"input":"secret"}',
            client_headers={},
        )
        payload = dict(event["payload"])
        encrypted = bytearray(base64.b64decode(payload["body_ciphertext_b64"]))
        encrypted[-1] ^= 0x01
        payload["body_ciphertext_b64"] = base64.b64encode(encrypted).decode("ascii")
        with self.assertRaisesRegex(ValueError, "authentication/decryption"):
            decrypt_provider_body(
                payload,
                run_id=self.run_id,
                direction="request",
                encryption_key=self.encryption_key,
            )

    def test_wrong_run_or_direction_cannot_decrypt_payload(self):
        event = self.proxy.capture_request(
            run_id=self.run_id,
            run_nonce=self.run_nonce,
            path="/v1/responses",
            body=b'{"input":"secret"}',
            client_headers={},
        )
        with self.assertRaises(ValueError):
            decrypt_provider_body(
                event["payload"],
                run_id="another-run",
                direction="request",
                encryption_key=self.encryption_key,
            )
        with self.assertRaises(ValueError):
            decrypt_provider_body(
                event["payload"],
                run_id=self.run_id,
                direction="response",
                encryption_key=self.encryption_key,
            )

    def test_default_sdk_signer_rejects_provider_http_event_types(self):
        sdk_collector = GatewayAuditCollector(self.journal, self.signing_key)
        with self.assertRaisesRegex(GatewayAuditServiceError, "event_type is unsupported"):
            sdk_collector.append_event({
                "sequence": 1,
                "event_type": "provider_http_request",
                "run_id": self.run_id,
                "run_nonce": self.run_nonce,
                "payload": {"must_not_enter_sdk_journal": True},
                "previous_hash": "0" * 64,
            })

    def test_run_lock_entry_is_reclaimed_after_request(self):
        run_id = "short-lived-provider-run"
        with self.proxy.run_lock(run_id):
            self.assertIn(run_id, self.proxy._run_locks)
        self.assertNotIn(run_id, self.proxy._run_locks)

    def test_plain_http_upstream_is_rejected_outside_explicit_tests(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            ProviderAPIProxy(
                collector=self.collector,
                provider_api_key="fake-provider-api-key-123456",
                client_token="proxy-token-" + ("x" * 48),
                body_encryption_key=self.encryption_key,
                upstream_base_url="http://127.0.0.1:8780",
            )

    def test_provider_origin_cannot_embed_credentials_or_paths(self):
        for origin in (
            "https://user:pass@api.openai.com",
            "https://api.openai.com/v1",
            "https://api.openai.com?override=1",
        ):
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    ProviderAPIProxy(
                        collector=self.collector,
                        provider_api_key="fake-provider-api-key-123456",
                        client_token="proxy-token-" + ("x" * 48),
                        body_encryption_key=self.encryption_key,
                        upstream_base_url=origin,
                    )


if __name__ == "__main__":
    unittest.main()
