"""Integration tests for the GHOSTCAP cross-organization receipt API."""
from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None

try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None

from ghostcap_v06.federation_service import (
    FederationConfigurationError,
    _load_config,
    create_federation_app,
)
from ghostcap_v06.transparency_log import (
    verify_inclusion_proof,
    verify_signed_checkpoint,
)
from ghostcap_v06.verification_bundle import (
    RECEIPT_SCHEMA,
    RECEIPT_SCHEMA_V1,
    _canonical_json_bytes,
    verify_verification_receipt,
)


@unittest.skipIf(Ed25519PrivateKey is None or TestClient is None, "capture-service test extras are required")
class FederationApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.database = self.root / "federation.sqlite3"
        self.verifier_a_private, self.verifier_a_public = self.keypair()
        self.verifier_b_private, self.verifier_b_public = self.keypair()
        self.log_private, self.log_public = self.keypair()

        self.token_a = "org-a-secret-token-" + ("a" * 40)
        self.token_b = "org-b-secret-token-" + ("b" * 40)
        self.organizations = {
            "org-a": {
                "token": self.token_a,
                "verifier_key_ids": ["verifier-a"],
                "can_submit": True,
                "read_all": False,
            },
            "org-b": {
                "token": self.token_b,
                "verifier_key_ids": ["verifier-b"],
                "can_submit": True,
                "read_all": True,
            },
        }
        self.app = create_federation_app(
            self.database,
            organizations=self.organizations,
            trusted_verifier_public_keys={
                "verifier-a": self.verifier_a_public,
                "verifier-b": self.verifier_b_public,
            },
            log_key_id="federation-log-1",
            log_private_key_pem=self.log_private,
            requests_per_window=200,
            rate_limit_window_seconds=3600,
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def keypair():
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

    def make_receipt(
        self, run_id: str, *, organization: str = "org-a",
        strict_success: bool = True, legacy_v1: bool = False,
    ):
        if organization == "org-a":
            key_id, private_pem = "verifier-a", self.verifier_a_private
        else:
            key_id, private_pem = "verifier-b", self.verifier_b_private
        payload = {
            "schema": RECEIPT_SCHEMA_V1 if legacy_v1 else RECEIPT_SCHEMA,
            "algorithm": "Ed25519",
            "verifier_key_id": key_id,
            "run_id": run_id,
            "task_id": "federation-api-regression",
            "bundle_manifest_sha256": hashlib.sha256((run_id + "-manifest").encode()).hexdigest(),
            "evidence_file_sha256": {
                "contract.json": hashlib.sha256((run_id + "-contract").encode()).hexdigest(),
                "trace.json": hashlib.sha256((run_id + "-trace").encode()).hexdigest(),
                "initial_state.json": hashlib.sha256((run_id + "-initial").encode()).hexdigest(),
                "final_state.json": hashlib.sha256((run_id + "-final").encode()).hexdigest(),
                "trace_signature.json": hashlib.sha256((run_id + "-signature").encode()).hexdigest(),
            },
            "verification_report_sha256": hashlib.sha256((run_id + "-report").encode()).hexdigest(),
            "strict_success": strict_success,
            "trace_signature_verified": True,
            "trace_signing_key_id": "capture-key-1",
            "evaluator_schema_version": "0.6.0",
            "issued_at": "2026-12-22T11:00:00Z",
        }
        if not legacy_v1:
            payload["action_receipt_assurance"] = {
                "required": False,
                "status": "not_required",
                "execution_assured": None,
            }
        receipt = dict(payload)
        signing_key = serialization.load_pem_private_key(private_pem, password=None)
        receipt["signature"] = base64.b64encode(
            signing_key.sign(_canonical_json_bytes(payload))
        ).decode("ascii")
        return receipt

    def auth(self, token):
        return {"Authorization": "Bearer " + token}

    def submit(self, receipt, token=None, idem="idempotency-key-0001"):
        return self.client.post(
            "/v1/receipts",
            headers={
                **self.auth(token or self.token_a),
                "Idempotency-Key": idem,
            },
            json={"receipt": receipt},
        )

    def test_submit_is_organization_bound_and_idempotent(self):
        receipt = self.make_receipt("federated-run-1")
        first = self.submit(receipt)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(first.json()["organization_id"], "org-a")
        self.assertFalse(first.json()["idempotent_replay"])
        replay = self.submit(receipt)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["idempotent_replay"])
        self.assertEqual(replay.json()["leaf_index"], first.json()["leaf_index"])

        # List consumers receive the signed v2 assurance summary, not just
        # strict_success, which is only the task-contract conclusion.
        listing = self.client.get("/v1/receipts", headers=self.auth(self.token_a))
        self.assertEqual(listing.status_code, 200, listing.text)
        listed = listing.json()["records"][0]
        self.assertEqual(listed["receipt_schema"], RECEIPT_SCHEMA)
        self.assertTrue(listed["strict_success"])
        self.assertTrue(listed["assured_success"])
        self.assertEqual(
            listed["action_receipt_assurance"],
            {"required": False, "status": "not_required", "execution_assured": None},
        )

        other_receipt = self.make_receipt("federated-run-different")
        conflict = self.submit(other_receipt)
        self.assertEqual(conflict.status_code, 409, conflict.text)

    def test_one_organization_cannot_submit_receipts_signed_by_another_org_key(self):
        receipt_b = self.make_receipt("org-b-run-1", organization="org-b")
        denied = self.submit(receipt_b, token=self.token_a, idem="cross-org-key-test-0001")
        self.assertEqual(denied.status_code, 403, denied.text)
        accepted = self.submit(receipt_b, token=self.token_b, idem="org-b-submission-0001")
        self.assertEqual(accepted.status_code, 201, accepted.text)

    def test_legacy_v1_receipt_remains_accepted_by_federation(self):
        receipt = self.make_receipt("federated-legacy-v1-run", legacy_v1=True)
        response = self.submit(receipt, idem="legacy-v1-receipt-0001")
        self.assertEqual(response.status_code, 201, response.text)
        detail = self.client.get(
            "/v1/receipts/" + response.json()["receipt_sha256"],
            headers=self.auth(self.token_a),
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["receipt"]["schema"], RECEIPT_SCHEMA_V1)
        verified = verify_verification_receipt(
            detail.json()["receipt"],
            trusted_verifier_public_keys={"verifier-a": self.verifier_a_public},
            expected_run_id="federated-legacy-v1-run",
        )
        self.assertTrue(verified["verified"], verified)
        self.assertIsNone(verified["assured_success"])

        listing = self.client.get("/v1/receipts", headers=self.auth(self.token_a))
        self.assertEqual(listing.status_code, 200, listing.text)
        listed = listing.json()["records"][0]
        self.assertEqual(listed["receipt_schema"], RECEIPT_SCHEMA_V1)
        self.assertIsNone(listed["assured_success"])
        self.assertIsNone(listed["action_receipt_assurance"])
        self.assertEqual(listed["assurance_scope"], "legacy_v1_task_contract_only")

    def test_invalid_or_tampered_receipt_is_rejected(self):
        receipt = self.make_receipt("tampered-run")
        receipt["strict_success"] = False
        response = self.submit(receipt, idem="tampered-receipt-key-0001")
        self.assertEqual(response.status_code, 422, response.text)

    def test_organization_read_scope_and_independent_inclusion_verification(self):
        receipt_a = self.make_receipt("private-org-a-run")
        receipt_b = self.make_receipt("visible-org-b-run", organization="org-b")
        submitted_a = self.submit(receipt_a, idem="receipt-a-idempotency-001")
        submitted_b = self.submit(receipt_b, token=self.token_b, idem="receipt-b-idempotency-001")
        self.assertEqual(submitted_a.status_code, 201, submitted_a.text)
        self.assertEqual(submitted_b.status_code, 201, submitted_b.text)

        digest_a = submitted_a.json()["receipt_sha256"]
        hidden_from_b = self.client.get(
            "/v1/receipts/" + digest_a, headers=self.auth(self.token_a)
        )
        # org-a can access its own receipt.
        self.assertEqual(hidden_from_b.status_code, 200, hidden_from_b.text)
        own_detail = hidden_from_b.json()
        self.assertEqual(own_detail["receipt"], receipt_a)
        self.assertTrue(verify_signed_checkpoint(
            own_detail["checkpoint"],
            trusted_log_public_keys={"federation-log-1": self.log_public},
            expected_log_id=own_detail["checkpoint"]["log_id"],
        )["verified"])
        proof_check = verify_inclusion_proof(
            own_detail["inclusion_proof"],
            expected_log_id=own_detail["checkpoint"]["log_id"],
            expected_root_hash=own_detail["checkpoint"]["root_hash"],
            expected_tree_size=own_detail["checkpoint"]["tree_size"],
        )
        self.assertTrue(proof_check["verified"], proof_check)
        self.assertTrue(verify_verification_receipt(
            proof_check["receipt"],
            trusted_verifier_public_keys={"verifier-a": self.verifier_a_public},
            expected_run_id="private-org-a-run",
        )["verified"])

        # org-b is explicitly a read-all participant and can retrieve the
        # org-a receipt; it still cannot submit under org-a's verifier key.
        cross_org_detail = self.client.get(
            "/v1/receipts/" + digest_a, headers=self.auth(self.token_b)
        )
        self.assertEqual(cross_org_detail.status_code, 200, cross_org_detail.text)
        own_list = self.client.get("/v1/receipts", headers=self.auth(self.token_a))
        self.assertEqual(own_list.status_code, 200, own_list.text)
        self.assertEqual([x["organization_id"] for x in own_list.json()["records"]], ["org-a"])
        all_list = self.client.get("/v1/receipts", headers=self.auth(self.token_b))
        self.assertEqual(all_list.status_code, 200, all_list.text)
        self.assertEqual(len(all_list.json()["records"]), 2)

    def test_receipt_detail_is_not_exposed_to_unprivileged_other_org(self):
        # Replace org-b's read_all privilege with the least-privilege setting.
        limited_orgs = {
            key: {**value, "read_all": False}
            for key, value in self.organizations.items()
        }
        app = create_federation_app(
            self.database,
            organizations=limited_orgs,
            trusted_verifier_public_keys={
                "verifier-a": self.verifier_a_public,
                "verifier-b": self.verifier_b_public,
            },
            log_key_id="federation-log-1",
            log_private_key_pem=self.log_private,
            requests_per_window=200,
            rate_limit_window_seconds=3600,
        )
        client = TestClient(app)
        receipt = self.make_receipt("limited-private-run")
        submitted = client.post(
            "/v1/receipts",
            headers={**self.auth(self.token_a), "Idempotency-Key": "limited-access-receipt-001"},
            json={"receipt": receipt},
        )
        self.assertEqual(submitted.status_code, 201, submitted.text)
        digest = submitted.json()["receipt_sha256"]
        denied = client.get("/v1/receipts/" + digest, headers=self.auth(self.token_b))
        self.assertEqual(denied.status_code, 404)

    def test_list_pagination_uses_stable_leaf_cursor(self):
        for number in range(3):
            receipt = self.make_receipt(f"page-run-{number}")
            response = self.submit(
                receipt,
                idem=f"pagination-idempotency-{number:04d}",
            )
            self.assertEqual(response.status_code, 201, response.text)
        first = self.client.get("/v1/receipts?limit=2", headers=self.auth(self.token_a))
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(len(first.json()["records"]), 2)
        cursor = first.json()["next_cursor"]
        second = self.client.get(
            f"/v1/receipts?cursor={cursor}&limit=2",
            headers=self.auth(self.token_a),
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(len(second.json()["records"]), 1)
        self.assertIsNone(second.json()["next_cursor"])

    def test_authentication_permissions_and_idempotency_header_are_required(self):
        receipt = self.make_receipt("auth-run")
        self.assertEqual(self.submit(receipt, token="unknown-token").status_code, 401)
        missing_key = self.client.post(
            "/v1/receipts",
            headers=self.auth(self.token_a),
            json={"receipt": receipt},
        )
        self.assertEqual(missing_key.status_code, 400)
        duplicate_header = self.client.post(
            "/v1/receipts",
            headers=[
                ("Authorization", "Bearer " + self.token_a),
                ("Idempotency-Key", "first-idempotency-key-0001"),
                ("Idempotency-Key", "second-idempotency-key-0002"),
            ],
            json={"receipt": receipt},
        )
        self.assertEqual(duplicate_header.status_code, 400, duplicate_header.text)

    def test_per_organization_rate_limit_returns_429(self):
        limited_app = create_federation_app(
            self.database,
            organizations=self.organizations,
            trusted_verifier_public_keys={
                "verifier-a": self.verifier_a_public,
                "verifier-b": self.verifier_b_public,
            },
            log_key_id="federation-log-1",
            log_private_key_pem=self.log_private,
            requests_per_window=2,
            rate_limit_window_seconds=3600,
        )
        client = TestClient(limited_app)
        self.assertEqual(client.get("/v1/receipts", headers=self.auth(self.token_a)).status_code, 200)
        self.assertEqual(client.get("/v1/receipts", headers=self.auth(self.token_a)).status_code, 200)
        limited = client.get("/v1/receipts", headers=self.auth(self.token_a))
        self.assertEqual(limited.status_code, 429, limited.text)

    def test_read_only_organization_cannot_submit(self):
        read_only_orgs = {
            "org-a": {**self.organizations["org-a"], "verifier_key_ids": [], "can_submit": False},
            "org-b": self.organizations["org-b"],
        }
        app = create_federation_app(
            self.database,
            organizations=read_only_orgs,
            trusted_verifier_public_keys={
                "verifier-a": self.verifier_a_public,
                "verifier-b": self.verifier_b_public,
            },
            log_key_id="federation-log-1",
            log_private_key_pem=self.log_private,
            requests_per_window=200,
            rate_limit_window_seconds=3600,
        )
        client = TestClient(app)
        response = client.post(
            "/v1/receipts",
            headers={**self.auth(self.token_a), "Idempotency-Key": "read-only-submission-0001"},
            json={"receipt": self.make_receipt("read-only-run")},
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_untrusted_verifier_key_fails_app_startup(self):
        with self.assertRaisesRegex(FederationConfigurationError, "is invalid"):
            create_federation_app(
                self.database,
                organizations=self.organizations,
                trusted_verifier_public_keys={
                    "verifier-a": b"not a PEM public key",
                    "verifier-b": self.verifier_b_public,
                },
                log_key_id="federation-log-1",
                log_private_key_pem=self.log_private,
            )

    def test_config_loader_requires_private_config_and_private_log_key(self):
        log_key_path = self.root / "log-private.pem"
        log_key_path.write_bytes(self.log_private)
        log_key_path.chmod(0o600)
        verifier_key_path = self.root / "verifier-a.pub.pem"
        verifier_key_path.write_bytes(self.verifier_a_public)
        config_path = self.root / "federation-config.json"
        config = {
            "database": "./var/federation.sqlite3",
            "log_key_id": "federation-log-1",
            "log_private_key_file": str(log_key_path),
            "trusted_verifier_public_key_files": {
                "verifier-a": str(verifier_key_path),
            },
            "organizations": {
                "org-a": {
                    "token": self.token_a,
                    "verifier_key_ids": ["verifier-a"],
                    "can_submit": True,
                    "read_all": False,
                },
            },
        }
        config_path.write_text(json.dumps(config), encoding="utf-8")
        config_path.chmod(0o600)
        loaded = _load_config(config_path)
        self.assertEqual(loaded["database"], self.root / "var/federation.sqlite3")
        self.assertEqual(loaded["log_key_id"], "federation-log-1")
        self.assertEqual(loaded["trusted_verifier_public_keys"]["verifier-a"], self.verifier_a_public)
        config_path.chmod(0o644)
        with self.assertRaisesRegex(FederationConfigurationError, "permissions must be 0600"):
            _load_config(config_path)

    def test_config_loader_rejects_excessively_nested_json(self):
        config_path = self.root / "deep-federation-config.json"
        config_path.write_text("[" * 101 + "0" + "]" * 101, encoding="utf-8")
        config_path.chmod(0o600)
        with self.assertRaisesRegex(
            FederationConfigurationError,
            "maximum JSON container nesting depth",
        ):
            _load_config(config_path)

    def test_configuration_rejects_shared_verifier_key_and_duplicate_tokens(self):
        shared = {
            "org-a": self.organizations["org-a"],
            "org-b": {**self.organizations["org-b"], "verifier_key_ids": ["verifier-a"]},
        }
        with self.assertRaisesRegex(FederationConfigurationError, "only one organization"):
            create_federation_app(
                self.database,
                organizations=shared,
                trusted_verifier_public_keys={
                    "verifier-a": self.verifier_a_public,
                    "verifier-b": self.verifier_b_public,
                },
                log_key_id="federation-log-1",
                log_private_key_pem=self.log_private,
            )
        duplicate_tokens = {
            "org-a": self.organizations["org-a"],
            "org-b": {**self.organizations["org-b"], "token": self.token_a},
        }
        with self.assertRaisesRegex(FederationConfigurationError, "must be unique"):
            create_federation_app(
                self.database,
                organizations=duplicate_tokens,
                trusted_verifier_public_keys={
                    "verifier-a": self.verifier_a_public,
                    "verifier-b": self.verifier_b_public,
                },
                log_key_id="federation-log-1",
                log_private_key_pem=self.log_private,
            )


if __name__ == "__main__":
    unittest.main()
