"""Offline tests for the read-only Stripe refund adapter."""
from __future__ import annotations

import base64
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import ghostcap_v06.stripe_refunds as stripe_refunds

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.external_attestations import verify_external_attestation
from ghostcap_v06.stripe_refunds import (
    STRIPE_API_VERSION,
    StripeAPIClient,
    StripeAdapterError,
    _read_private_key_file,
    _write_private_output,
    create_stripe_refund_attestation,
)


def pem_keypair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


class FakeStripeTransport:
    def __init__(self, account=None, refund=None):
        self.account = account or {"id": "acct_1234567890", "object": "account"}
        self.refund = refund or {
            "id": "re_123456789012",
            "object": "refund",
            "amount": 4250,
            "currency": "inr",
            "charge": "ch_123456789012",
            "payment_intent": "pi_123456789012",
            "status": "succeeded",
            "created": 1797928200,
            "reason": "requested_by_customer",
            "metadata": {"customer_email": "must-not-be-copied"},
            "receipt_number": "must-not-be-copied",
        }
        self.calls = []
        self.responses = []

    def __call__(self, method, url, headers, timeout):
        self.calls.append((method, url, dict(headers), timeout))
        if self.responses:
            return self.responses.pop(0)
        if url.endswith("/v1/accounts/acct_1234567890"):
            body, content_type = self.account, "application/json"
        elif url.endswith("/v1/refunds/re_123456789012"):
            body, content_type = self.refund, "application/json"
        else:
            return 404, b'{"error":"not found"}', "application/json"
        return 200, json.dumps(body).encode("utf-8"), content_type


class StripeRefundAdapterTests(unittest.TestCase):
    def setUp(self):
        self.account_id = "acct_1234567890"
        self.refund_id = "re_123456789012"
        self.transport = FakeStripeTransport()
        self.client = StripeAPIClient(
            "sk_test_unit_test_key",
            transport=self.transport,
        )
        self.private_pem, self.public_pem = pem_keypair()

    def test_reads_account_then_refund_using_only_get(self):
        evidence = self.client.retrieve_refund(self.account_id, self.refund_id)
        self.assertEqual(len(self.transport.calls), 2)
        self.assertEqual([call[0] for call in self.transport.calls], ["GET", "GET"])
        self.assertTrue(self.transport.calls[0][1].endswith("/v1/accounts/" + self.account_id))
        self.assertTrue(self.transport.calls[1][1].endswith("/v1/refunds/" + self.refund_id))
        self.assertNotIn("Stripe-Account", self.transport.calls[0][2])
        self.assertEqual(self.transport.calls[1][2]["Stripe-Account"], self.account_id)
        for _, _, headers, timeout in self.transport.calls:
            decoded = base64.b64decode(headers["Authorization"].split(" ", 1)[1]).decode()
            self.assertEqual(decoded, "sk_test_unit_test_key:")
            self.assertEqual(headers["Stripe-Version"], STRIPE_API_VERSION)
            self.assertGreaterEqual(timeout, 1)
        self.assertEqual(evidence["account_id"], self.account_id)
        self.assertEqual(evidence["refund_id"], self.refund_id)
        self.assertEqual(evidence["amount_minor"], 4250)
        self.assertEqual(evidence["currency"], "inr")
        self.assertEqual(evidence["status"], "succeeded")
        self.assertNotIn("metadata", evidence)
        self.assertNotIn("receipt_number", evidence)

    def test_creates_signed_attestation_bound_to_account_run_task_action(self):
        package = create_stripe_refund_attestation(
            self.client,
            account_id=self.account_id,
            refund_id=self.refund_id,
            issuer_id="stripe-auditor",
            key_id="stripe-auditor-key-1",
            run_id="refund-run-001",
            task_id="refund-task-001",
            action_id="refund-attempt-1",
            tool_call_id="stripe-tool-call-001",
            contract_sha256="a" * 64,
            issuer_private_key_pem=self.private_pem,
        )
        report = verify_external_attestation(
            package,
            trusted_issuer_public_keys={"stripe-auditor": {"stripe-auditor-key-1": self.public_pem}},
            trusted_source_systems={"stripe-auditor": {"stripe-connect:" + self.account_id}},
            expected_run_id="refund-run-001",
            expected_task_id="refund-task-001",
            expected_action_id="refund-attempt-1",
        )
        self.assertTrue(report["verified"], report)
        self.assertEqual(report["outcome"], "succeeded")
        self.assertEqual(report["source_record_id"], self.refund_id)
        self.assertEqual(package["evidence"]["account_id"], self.account_id)
        self.assertEqual(package["evidence"]["tool_call_id"], "stripe-tool-call-001")
        self.assertEqual(package["evidence"]["contract_sha256"], "a" * 64)

    def test_signed_failed_pending_canceled_and_unknown_statuses_are_preserved(self):
        cases = [
            ("failed", "failed"),
            ("pending", "pending"),
            ("requires_action", "pending"),
            ("canceled", "canceled"),
            ("a_future_provider_status", "unknown"),
        ]
        for provider_status, expected_outcome in cases:
            with self.subTest(status=provider_status):
                transport = FakeStripeTransport()
                transport.refund["status"] = provider_status
                client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
                package = create_stripe_refund_attestation(
                    client,
                    account_id=self.account_id,
                    refund_id=self.refund_id,
                    issuer_id="stripe-auditor",
                    key_id="stripe-auditor-key-1",
                    run_id="refund-run-002",
                    task_id="refund-task-002",
                    action_id="refund-attempt-2",
                    tool_call_id="stripe-tool-call-002",
                    contract_sha256="b" * 64,
                    issuer_private_key_pem=self.private_pem,
                )
                report = verify_external_attestation(
                    package,
                    trusted_issuer_public_keys={"stripe-auditor": {"stripe-auditor-key-1": self.public_pem}},
                    trusted_source_systems={"stripe-auditor": {"stripe-connect:" + self.account_id}},
                    expected_run_id="refund-run-002",
                    expected_task_id="refund-task-002",
                    expected_action_id="refund-attempt-2",
                )
                self.assertTrue(report["verified"], report)
                self.assertEqual(report["outcome"], expected_outcome)

    def test_response_must_match_requested_account_and_refund_ids(self):
        transport = FakeStripeTransport()
        transport.account["id"] = "acct_other123456"
        client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
        with self.assertRaisesRegex(StripeAdapterError, "account response identity"):
            client.retrieve_refund(self.account_id, self.refund_id)

        transport = FakeStripeTransport()
        transport.refund["id"] = "re_other123456"
        client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
        with self.assertRaisesRegex(StripeAdapterError, "refund response identity"):
            client.retrieve_refund(self.account_id, self.refund_id)

    def test_test_live_mode_is_derived_from_authenticated_api_key_scope(self):
        test_evidence = self.client.retrieve_refund(self.account_id, self.refund_id)
        self.assertEqual(test_evidence["api_key_mode"], "test")
        live_transport = FakeStripeTransport()
        live_client = StripeAPIClient("sk_live_unit_test_key", transport=live_transport)
        live_evidence = live_client.retrieve_refund(self.account_id, self.refund_id)
        self.assertEqual(live_evidence["api_key_mode"], "live")
        self.assertNotIn("livemode", live_evidence)

    def test_null_provider_status_is_preserved_as_unknown(self):
        transport = FakeStripeTransport()
        transport.refund["status"] = None
        client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
        evidence = client.retrieve_refund(self.account_id, self.refund_id)
        self.assertEqual(evidence["status"], "unknown")

    def test_refund_fields_are_type_checked_without_bool_integer_coercion(self):
        for field, value, message in [
            ("amount", True, "positive integer"),
            ("amount", 0, "positive integer"),
            ("created", True, "Unix timestamp"),
            ("currency", "INR", "lowercase three-letter"),
            ("status", "", "status"),
        ]:
            with self.subTest(field=field, value=value):
                transport = FakeStripeTransport()
                transport.refund[field] = value
                client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
                with self.assertRaisesRegex(StripeAdapterError, message):
                    client.retrieve_refund(self.account_id, self.refund_id)

    def test_nullable_charge_and_payment_intent_are_preserved(self):
        transport = FakeStripeTransport()
        transport.refund["charge"] = None
        transport.refund["payment_intent"] = None
        client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
        evidence = client.retrieve_refund(self.account_id, self.refund_id)
        self.assertIsNone(evidence["charge_id"])
        self.assertIsNone(evidence["payment_intent_id"])
        self.assertEqual(evidence["refund_id"], self.refund_id)

    def test_charge_and_payment_intent_may_be_expanded_objects(self):
        transport = FakeStripeTransport()
        transport.refund["charge"] = {"id": "ch_123456789012", "object": "charge"}
        transport.refund["payment_intent"] = {"id": "pi_123456789012", "object": "payment_intent"}
        client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
        evidence = client.retrieve_refund(self.account_id, self.refund_id)
        self.assertEqual(evidence["charge_id"], "ch_123456789012")
        self.assertEqual(evidence["payment_intent_id"], "pi_123456789012")

    def test_account_and_refund_ids_are_validated_before_network(self):
        with self.assertRaises(ValueError):
            self.client.retrieve_refund("not-an-account", self.refund_id)
        with self.assertRaises(ValueError):
            self.client.retrieve_refund(self.account_id, "not-a-refund")
        self.assertEqual(self.transport.calls, [])

    def test_api_errors_are_sanitized_and_redirects_are_not_followed(self):
        self.transport.responses = [
            (200, json.dumps(self.transport.account).encode(), "application/json"),
            (401, b'{"error":"secret-key-should-not-appear"}', "application/json"),
        ]
        with self.assertRaises(StripeAdapterError) as caught:
            self.client.retrieve_refund(self.account_id, self.refund_id)
        self.assertNotIn("secret-key-should-not-appear", str(caught.exception))
        self.assertIn("HTTP 401", str(caught.exception))

        transport = FakeStripeTransport()
        transport.responses = [(302, b"", "text/plain")]
        client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
        with self.assertRaisesRegex(StripeAdapterError, "HTTP 302"):
            client.retrieve_refund(self.account_id, self.refund_id)
        self.assertEqual(len(transport.calls), 1)

    def test_content_type_malformed_json_duplicate_keys_and_oversized_body_fail(self):
        for response, expected in [
            ((200, b'{"id":"acct_1234567890","object":"account"}', "text/plain"), "application/json"),
            ((200, b'{"id":"acct_1234567890","id":"acct_other123456","object":"account"}', "application/json"), "malformed strict JSON"),
            ((200, b'{"id":"acct_1234567890","object":"account","v":NaN}', "application/json"), "malformed strict JSON"),
            ((200, b" " * (1024 * 1024 + 1), "application/json"), "size limit"),
        ]:
            with self.subTest(expected=expected):
                transport = FakeStripeTransport()
                transport.responses = [response]
                client = StripeAPIClient("sk_test_unit_test_key", transport=transport)
                with self.assertRaisesRegex(StripeAdapterError, expected):
                    client.retrieve_refund(self.account_id, self.refund_id)

    def test_api_key_and_api_version_validation_is_fail_closed(self):
        for key in ["", "pk_test_publishable", "sk_test_bad\nheader", "sk_live_bad\rheader"]:
            with self.subTest(key=key[:8]):
                with self.assertRaises(ValueError):
                    StripeAPIClient(key, transport=self.transport)
        with self.assertRaises(ValueError):
            StripeAPIClient("sk_test_valid", api_version="2026-12-16\r\nX-Evil: yes")

    def test_private_output_is_exclusive_and_private(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "attestation.json"
            _write_private_output(target, '{"safe": true}\n')
            self.assertEqual(target.read_text(encoding="utf-8"), '{"safe": true}\n')
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                _write_private_output(target, '{"overwrite": true}\n')

    def test_private_key_file_must_be_regular_and_private(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "issuer.pem"
            key_path.write_bytes(self.private_pem)
            if os.name == "posix":
                key_path.chmod(0o600)
            self.assertEqual(_read_private_key_file(key_path), self.private_pem)
            link_path = Path(directory) / "issuer-link.pem"
            link_path.symlink_to(key_path)
            with self.assertRaisesRegex(ValueError, "non-symlink"):
                _read_private_key_file(link_path)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                _read_private_key_file(Path(directory))

            if os.name == "posix":
                key_path.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "mode 0600"):
                    _read_private_key_file(key_path)
                key_path.chmod(0o600)

            oversized_path = Path(directory) / "oversized.pem"
            oversized_path.write_bytes(b"x" * (64 * 1024 + 1))
            if os.name == "posix":
                oversized_path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "between 1 byte and 64 KiB"):
                _read_private_key_file(oversized_path)


class StripeRefundCliTests(unittest.TestCase):
    def setUp(self):
        self.account_id = "acct_1234567890"
        self.refund_id = "re_123456789012"
        self.private_pem, self.public_pem = pem_keypair()

    def _arguments(self, key_path: Path, output_path: Path) -> list[str]:
        return [
            "--account-id", self.account_id,
            "--refund-id", self.refund_id,
            "--run-id", "cli-refund-run-001",
            "--task-id", "cli-refund-task-001",
            "--action-id", "refund-action-001",
            "--tool-call-id", "stripe-cli-call-001",
            "--contract-sha256", "c" * 64,
            "--issuer-id", "stripe-auditor",
            "--key-id", "stripe-auditor-key-1",
            "--issuer-private-key-file", str(key_path),
            "--test-mode-only",
            "--out", str(output_path),
        ]

    def test_cli_requires_api_key_from_environment_and_never_writes_partial_output(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "issuer.pem"
            key_path.write_bytes(self.private_pem)
            if os.name == "posix":
                key_path.chmod(0o600)
            output_path = Path(directory) / "attestation.json"
            stderr = StringIO()
            with patch.dict(os.environ, {}, clear=True), redirect_stderr(stderr):
                result = stripe_refunds.main(self._arguments(key_path, output_path))
            self.assertEqual(result, 2)
            self.assertIn("GHOSTCAP_STRIPE_SECRET_KEY", stderr.getvalue())
            self.assertFalse(output_path.exists())


    def test_cli_test_mode_guard_rejects_live_key_before_network_access(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "issuer.pem"
            key_path.write_bytes(self.private_pem)
            if os.name == "posix":
                key_path.chmod(0o600)
            output_path = Path(directory) / "attestation.json"
            transport = FakeStripeTransport()
            stderr = StringIO()
            with (
                patch.dict(
                    os.environ,
                    {"GHOSTCAP_STRIPE_SECRET_KEY": "sk_live_must_not_be_used"},
                    clear=True,
                ),
                patch("ghostcap_v06.stripe_refunds._urllib_get", new=transport),
                redirect_stderr(stderr),
            ):
                result = stripe_refunds.main(self._arguments(key_path, output_path))

            self.assertEqual(result, 2)
            self.assertIn("--test-mode-only refuses a live-mode", stderr.getvalue())
            self.assertEqual(transport.calls, [])
            self.assertFalse(output_path.exists())

    def test_cli_writes_verifiable_private_attestation_without_exposing_api_key(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "issuer.pem"
            key_path.write_bytes(self.private_pem)
            if os.name == "posix":
                key_path.chmod(0o600)
            output_path = Path(directory) / "attestation.json"
            api_key = "sk_test_cli_secret_must_not_be_written"
            stdout = StringIO()
            fake_transport = FakeStripeTransport()
            with (
                patch.dict(os.environ, {"GHOSTCAP_STRIPE_SECRET_KEY": api_key}, clear=True),
                patch("ghostcap_v06.stripe_refunds._urllib_get", new=fake_transport),
                redirect_stdout(stdout),
            ):
                result = stripe_refunds.main(self._arguments(key_path, output_path))

            self.assertEqual(result, 0, stdout.getvalue())
            self.assertEqual(len(fake_transport.calls), 2)
            self.assertTrue(all(call[0] == "GET" for call in fake_transport.calls))
            encoded = output_path.read_text(encoding="utf-8")
            self.assertNotIn(api_key, encoded)
            self.assertNotIn(api_key, stdout.getvalue())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(output_path.stat().st_mode), 0o600)

            package = json.loads(encoded)
            report = verify_external_attestation(
                package,
                trusted_issuer_public_keys={
                    "stripe-auditor": {"stripe-auditor-key-1": self.public_pem},
                },
                trusted_source_systems={
                    "stripe-auditor": {"stripe-connect:" + self.account_id},
                },
                expected_run_id="cli-refund-run-001",
                expected_task_id="cli-refund-task-001",
                expected_action_id="refund-action-001",
            )
            self.assertTrue(report["verified"], report)

    def test_cli_refuses_to_overwrite_existing_attestation_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "issuer.pem"
            key_path.write_bytes(self.private_pem)
            if os.name == "posix":
                key_path.chmod(0o600)
            output_path = Path(directory) / "attestation.json"
            output_path.write_text("preserve-existing-content", encoding="utf-8")
            api_key = "sk_test_cli_secret"
            stderr = StringIO()
            with (
                patch.dict(os.environ, {"GHOSTCAP_STRIPE_SECRET_KEY": api_key}, clear=True),
                patch("ghostcap_v06.stripe_refunds._urllib_get", new=FakeStripeTransport()),
                redirect_stderr(stderr),
            ):
                result = stripe_refunds.main(self._arguments(key_path, output_path))
            self.assertEqual(result, 2)
            self.assertIn("File exists", stderr.getvalue())
            self.assertEqual(
                output_path.read_text(encoding="utf-8"),
                "preserve-existing-content",
            )


if __name__ == "__main__":
    unittest.main()
