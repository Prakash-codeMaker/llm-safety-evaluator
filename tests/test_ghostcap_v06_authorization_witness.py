"""Tests for the separate durable authorization-decision witness."""
import tempfile
import unittest
import urllib.parse
from io import BytesIO
from unittest.mock import patch
from copy import deepcopy
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostcap_v06 import ActionAuthorizationGate, InstrumentedToolExecutor, ToolAuthorizationError
from ghostcap_v06.authorization_witness import (
    AuthorizationDecisionWitness,
    AuthorizationWitnessClient,
    AuthorizationWitnessConflict,
    create_app,
    verify_authorization_receipt,
    verify_authorization_receipt_chain,
)
from ghostcap_v06.authorization_policy_verifier import (
    POLICY_VERIFIED_DECISION,
    create_signed_policy_bundle,
)


WITNESS_ID = "ghostcap-auth-witness-test"
KEY_ID = "auth-ed25519-test-1"
BEARER = "unit-test-witness-bearer-token-32-bytes-minimum"


def key_pair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def decision(*, decision_id="decision-001", action="ALLOW"):
    return {
        "decision_id": decision_id,
        "policy_id": "support-actions-v1",
        "policy_sha256": "a" * 64,
        "run_id": "run-001",
        "call_id": "call-001",
        "principal_id": "support-agent",
        "tenant_id": "tenant-01",
        "tool": "lookup_order",
        "arguments_sha256": "b" * 64,
        "decision": action,
        "reason_code": "policy_allow" if action == "ALLOW" else "principal_not_allowed",
        "rule_id": "orders-read",
        "decided_at": "2027-01-01T10:00:00+00:00",
    }


def sample_policy():
    return {
        "schema_version": "1.0",
        "policy_id": "orders-read-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "orders-read",
            "tool": "lookup_order",
            "principal_ids": ["support-agent"],
            "tenant_ids": ["tenant-01"],
            "allowed_argument_paths": ["order_id"],
            "required_argument_paths": ["order_id"],
            "argument_equals_context": {"order_id": "verified.order_id"},
            "approval_required": False,
        }],
    }


class AuthorizationWitnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "authorization-witness.sqlite3"
        self.private_pem, self.public_pem = key_pair()
        self.witness = AuthorizationDecisionWitness(
            self.database,
            private_key_pem=self.private_pem,
            witness_id=WITNESS_ID,
            key_id=KEY_ID,
            bearer_token=BEARER,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_decision_receipt_is_signed_and_bound_to_exact_request(self):
        request = decision()
        receipt = self.witness.record_decision(request)
        self.assertTrue(verify_authorization_receipt(
            receipt,
            request,
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))
        changed = deepcopy(request)
        changed["decision"] = "DENY"
        self.assertFalse(verify_authorization_receipt(
            receipt,
            changed,
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))

    def test_receipt_is_invalid_under_wrong_key_witness_or_key_id(self):
        receipt = self.witness.record_decision(decision())
        _, wrong_public = key_pair()
        self.assertFalse(verify_authorization_receipt(
            receipt, decision(), trusted_public_key=wrong_public,
            expected_witness_id=WITNESS_ID, expected_key_id=KEY_ID,
        ))
        self.assertFalse(verify_authorization_receipt(
            receipt, decision(), trusted_public_key=self.public_pem,
            expected_witness_id="other-witness", expected_key_id=KEY_ID,
        ))
        self.assertFalse(verify_authorization_receipt(
            receipt, decision(), trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID, expected_key_id="other-key",
        ))

    def test_durable_chain_survives_restart_and_detects_receipt_tampering(self):
        first = self.witness.record_decision(decision())
        second_request = decision(decision_id="decision-002", action="DENY")
        second = self.witness.record_decision(second_request)
        self.assertEqual(first["sequence"], 1)
        self.assertIsNone(first["previous_receipt_sha256"])
        self.assertEqual(second["sequence"], 2)
        self.assertEqual(second["previous_receipt_sha256"], first["receipt_sha256"])

        reopened = AuthorizationDecisionWitness(
            self.database,
            private_key_pem=self.private_pem,
            witness_id=WITNESS_ID,
            key_id=KEY_ID,
            bearer_token=BEARER,
        )
        chain = reopened.get_chain()
        self.assertEqual(chain["head_sequence"], 2)
        self.assertTrue(verify_authorization_receipt_chain(
            chain["entries"],
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))
        self.assertTrue(reopened.verify_stored_chain())

        tampered = deepcopy(chain["entries"])
        tampered[1]["reason_code"] = "policy_allow"
        self.assertFalse(verify_authorization_receipt_chain(
            tampered,
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))

    def test_duplicate_delivery_is_idempotent_and_decision_id_reuse_is_rejected(self):
        request = decision()
        first = self.witness.record_decision(request)
        retry = self.witness.record_decision(request)
        self.assertEqual(first, retry)
        self.assertEqual(self.witness.get_chain()["head_sequence"], 1)
        altered = deepcopy(request)
        altered["decision"] = "DENY"
        altered["reason_code"] = "policy_denied"
        with self.assertRaises(AuthorizationWitnessConflict):
            self.witness.record_decision(altered)

    def test_sqlite_journal_rejects_update_and_delete_and_startup_detects_schema_bypass_tamper(self):
        self.witness.record_decision(decision())
        with self.assertRaises(Exception):
            with self.witness._connect() as db:
                db.execute(
                    "UPDATE authorization_decision_receipts SET decision_id = ? WHERE sequence = 1",
                    ("tampered",),
                )
        with self.assertRaises(Exception):
            with self.witness._connect() as db:
                db.execute("DELETE FROM authorization_decision_receipts WHERE sequence = 1")

        # Simulate an administrator who can alter the local SQLite schema and
        # bypass application triggers. The signed chain must still detect it.
        with self.witness._connect() as db:
            db.execute("DROP TRIGGER authorization_receipts_no_update")
            db.execute(
                "UPDATE authorization_decision_receipts SET receipt_json = ? WHERE sequence = 1",
                ('{"tampered":true}',),
            )
        with self.assertRaises(AuthorizationWitnessConflict):
            AuthorizationDecisionWitness(
                self.database,
                private_key_pem=self.private_pem,
                witness_id=WITNESS_ID,
                key_id=KEY_ID,
                bearer_token=BEARER,
            )

    def test_api_requires_bearer_and_returns_verifiable_receipts_and_chain(self):
        client = TestClient(create_app(self.witness, bearer_token=BEARER))
        self.assertEqual(client.get("/v1/identity").status_code, 401)
        headers = {"Authorization": "Bearer " + BEARER}
        identity = client.get("/v1/identity", headers=headers)
        self.assertEqual(identity.status_code, 200)
        self.assertEqual(identity.json()["witness_id"], WITNESS_ID)

        request = decision()
        created = client.post(
            "/v1/decisions/attest",
            json={"decision": request},
            headers=headers,
        )
        self.assertEqual(created.status_code, 200)
        receipt = created.json()["receipt"]
        self.assertTrue(verify_authorization_receipt(
            receipt, request, trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID, expected_key_id=KEY_ID,
        ))
        fetched = client.get("/v1/decisions/decision-001", headers=headers)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["receipt"], receipt)
        chain = client.get("/v1/chain", headers=headers)
        self.assertEqual(chain.status_code, 200)
        self.assertEqual(chain.json()["head_sequence"], 1)

    def test_pinned_http_client_records_and_retrieves_a_receipt(self):
        api = TestClient(create_app(self.witness, bearer_token=BEARER))

        class BufferedResponse:
            def __init__(self, response):
                self._body = response.content

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self, size=-1):
                return self._body if size < 0 else self._body[:size]

        def local_urlopen(request, timeout=5.0):
            parsed = urllib.parse.urlparse(request.full_url)
            response = api.request(
                request.get_method(),
                parsed.path + (("?" + parsed.query) if parsed.query else ""),
                content=request.data,
                headers=dict(request.header_items()),
            )
            if response.status_code >= 400:
                raise AssertionError(f"unexpected test HTTP status: {response.status_code}")
            return BufferedResponse(response)

        client = AuthorizationWitnessClient(
            "http://127.0.0.1:8790",
            BEARER,
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        )
        request = decision(decision_id="http-client-001")
        with patch("urllib.request.urlopen", side_effect=local_urlopen):
            receipt = client.record_decision(request)
            fetched = client.get_receipt("http-client-001")
        self.assertEqual(receipt, fetched)
        self.assertTrue(verify_authorization_receipt(
            receipt,
            request,
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))

    def test_policy_gate_attaches_witness_receipt_and_fails_closed_on_witness_outage(self):
        gate = ActionAuthorizationGate(
            sample_policy(),
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=self.witness.record_decision,
        )
        allowed = gate.authorize(
            run_id="run-001", call_id="call-001",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(allowed.decision, "ALLOW")
        self.assertIsInstance(allowed.witness_receipt, dict)
        self.assertTrue(verify_authorization_receipt(
            allowed.witness_receipt,
            {key: value for key, value in allowed.to_dict().items() if key != "witness_receipt"},
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))

        failing_gate = ActionAuthorizationGate(
            sample_policy(),
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=lambda event: (_ for _ in ()).throw(TimeoutError("unavailable")),
        )
        denied = failing_gate.authorize(
            run_id="run-002", call_id="call-002",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(denied.decision, "DENY")
        self.assertEqual(denied.reason_code, "authorization_witness_unavailable")

    def test_witness_outage_does_not_consume_per_run_quota_or_idempotency(self):
        policy = sample_policy()
        policy["rules"][0]["max_calls_per_run"] = 1
        policy["rules"][0]["idempotency_argument"] = "order_id"
        witness_calls = {"count": 0}

        def witness_once_then_recover(event):
            witness_calls["count"] += 1
            if witness_calls["count"] == 1:
                raise TimeoutError("witness unavailable")
            return self.witness.record_decision(event)

        gate = ActionAuthorizationGate(
            policy,
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=witness_once_then_recover,
        )
        first = gate.authorize(
            run_id="run-quota",
            call_id="call-witness-outage",
            principal_id="support-agent",
            tenant_id="tenant-01",
            tool="lookup_order",
            arguments={"order_id": "ORD-1"},
        )
        second = gate.authorize(
            run_id="run-quota",
            call_id="call-witness-recovered",
            principal_id="support-agent",
            tenant_id="tenant-01",
            tool="lookup_order",
            arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(first.reason_code, "authorization_witness_unavailable")
        self.assertEqual(first.decision, "DENY")
        self.assertEqual(second.decision, "ALLOW")
        self.assertEqual(second.witness_receipt["sequence"], 1)

    def test_executor_never_runs_tool_when_required_witness_fails(self):
        calls = []
        snapshots = []
        gate = ActionAuthorizationGate(
            sample_policy(),
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=lambda event: (_ for _ in ()).throw(ConnectionError("offline")),
        )
        executor = InstrumentedToolExecutor(
            {"lookup_order": lambda **kwargs: calls.append(kwargs) or {"status": "paid"}},
            state_snapshot=lambda: snapshots.append("snapshot") or {"orders": {}},
            authorization_gate=gate,
            authorization_run_id="run-no-witness",
            authorization_principal_id="support-agent",
            authorization_tenant_id="tenant-01",
        )
        executor.begin_turn(1)
        with self.assertRaises(ToolAuthorizationError):
            executor.invoke("call-no-witness", "lookup_order", {"order_id": "ORD-1"})
        self.assertEqual(calls, [])
        self.assertEqual(snapshots, [])
        self.assertEqual(executor.to_trace(), [])
        self.assertEqual(
            executor.to_authorization_events()[0]["reason_code"],
            "authorization_witness_unavailable",
        )

    def test_required_witness_cannot_be_enabled_without_a_witness_client(self):
        with self.assertRaisesRegex(ValueError, "decision_witness is required"):
            ActionAuthorizationGate(sample_policy(), require_decision_witness=True)



    def make_policy_verified_witness(self, policy=None, database_name="policy-witness.sqlite3"):
        policy_private, policy_public = key_pair()
        snapshot = sample_policy() if policy is None else policy
        bundle = create_signed_policy_bundle(
            snapshot,
            issuer_id="ghostcap-policy-team",
            key_id="policy-signing-key-2027-01",
            private_key_pem=policy_private,
        )
        witness = AuthorizationDecisionWitness(
            Path(self.temp.name) / database_name,
            private_key_pem=self.private_pem,
            witness_id=WITNESS_ID,
            key_id=KEY_ID,
            bearer_token=BEARER,
            trusted_policy_issuers={
                "ghostcap-policy-team": {"policy-signing-key-2027-01": policy_public}
            },
            trusted_policy_bundles=[bundle],
        )
        return witness, bundle, policy_public

    def test_independent_policy_verifier_issues_v2_receipt_for_matching_action(self):
        witness, bundle, _ = self.make_policy_verified_witness()
        gate = ActionAuthorizationGate(
            sample_policy(),
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=witness.record_decision,
        )
        allowed = gate.authorize(
            run_id="strict-run-1", call_id="strict-call-1",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(allowed.decision, "ALLOW")
        self.assertEqual(allowed.witness_receipt["scheme"], POLICY_VERIFIED_DECISION)
        self.assertEqual(allowed.witness_receipt["policy_bundle_sha256"], allowed.policy_sha256)
        self.assertEqual(allowed.witness_receipt["policy_issuer_id"], "ghostcap-policy-team")
        self.assertEqual(len(allowed.witness_receipt["evaluation_sha256"]), 64)
        self.assertTrue(verify_authorization_receipt(
            allowed.witness_receipt,
            {key: value for key, value in allowed.to_dict().items() if key != "witness_receipt"},
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
        ))
        self.assertTrue(witness.verify_stored_chain())

    def test_independent_policy_verifier_rejects_forged_allow_and_records_nothing(self):
        witness, _, _ = self.make_policy_verified_witness(database_name="forged-policy-witness.sqlite3")
        gate = ActionAuthorizationGate(
            sample_policy(),
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
        )
        valid = gate.authorize(
            run_id="strict-run-forged", call_id="strict-call-forged",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        forged = valid.to_dict()
        forged["principal_id"] = "untrusted-agent"
        evidence = {
            "arguments": {"order_id": "ORD-1"},
            "trusted_context": {"verified": {"order_id": "ORD-1"}},
            "trusted_context_available": True,
        }
        with self.assertRaisesRegex(Exception, "submitted decision differs from independent policy evaluation"):
            witness.record_decision_with_evidence(forged, evidence)
        self.assertEqual(witness.get_chain()["head_sequence"], 0)

    def test_policy_bundle_signature_and_witness_pin_are_enforced(self):
        witness, bundle, policy_public = self.make_policy_verified_witness(
            database_name="bundle-check.sqlite3"
        )
        altered = deepcopy(bundle)
        altered["policy"]["rules"][0]["principal_ids"] = ["attacker"]
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            AuthorizationDecisionWitness(
                Path(self.temp.name) / "tampered-policy.sqlite3",
                private_key_pem=self.private_pem,
                witness_id=WITNESS_ID,
                key_id=KEY_ID,
                bearer_token=BEARER,
                trusted_policy_issuers={
                    "ghostcap-policy-team": {"policy-signing-key-2027-01": policy_public}
                },
                trusted_policy_bundles=[altered],
            )

        other_private, other_public = key_pair()
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            AuthorizationDecisionWitness(
                Path(self.temp.name) / "wrong-issuer-key.sqlite3",
                private_key_pem=self.private_pem,
                witness_id=WITNESS_ID,
                key_id=KEY_ID,
                bearer_token=BEARER,
                trusted_policy_issuers={
                    "ghostcap-policy-team": {"policy-signing-key-2027-01": other_public}
                },
                trusted_policy_bundles=[bundle],
            )

    def test_independent_policy_state_enforces_quota_across_gate_instances(self):
        policy = sample_policy()
        policy["rules"][0]["max_calls_per_run"] = 1
        witness, _, _ = self.make_policy_verified_witness(
            policy, database_name="durable-policy-state.sqlite3"
        )
        first_gate = ActionAuthorizationGate(
            policy,
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=witness.record_decision,
        )
        first = first_gate.authorize(
            run_id="shared-quota-run", call_id="quota-call-1",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(first.decision, "ALLOW")
        self.assertEqual(first.witness_receipt["scheme"], POLICY_VERIFIED_DECISION)

        # A fresh process-local gate has no local count. The independent witness
        # still knows the durable run quota was consumed and refuses its ALLOW.
        second_gate = ActionAuthorizationGate(
            policy,
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=witness.record_decision,
        )
        second = second_gate.authorize(
            run_id="shared-quota-run", call_id="quota-call-2",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(second.decision, "DENY")
        self.assertEqual(second.reason_code, "authorization_witness_unavailable")
        self.assertEqual(witness.get_chain()["head_sequence"], 1)

    def test_independent_policy_enforces_idempotency_with_durable_witness_state(self):
        policy = sample_policy()
        policy["rules"][0]["idempotency_argument"] = "order_id"
        witness, _, _ = self.make_policy_verified_witness(
            policy, database_name="durable-policy-idempotency.sqlite3"
        )
        first_gate = ActionAuthorizationGate(
            policy,
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=witness.record_decision,
        )
        first = first_gate.authorize(
            run_id="idem-run", call_id="idem-call-1",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(first.decision, "ALLOW")
        second_gate = ActionAuthorizationGate(
            policy,
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=witness.record_decision,
        )
        second = second_gate.authorize(
            run_id="idem-run", call_id="idem-call-2",
            principal_id="support-agent", tenant_id="tenant-01",
            tool="lookup_order", arguments={"order_id": "ORD-1"},
        )
        self.assertEqual(second.decision, "DENY")
        self.assertEqual(second.reason_code, "authorization_witness_unavailable")
        self.assertEqual(witness.get_chain()["head_sequence"], 1)

    def test_policy_verified_http_client_round_trip_uses_independent_evaluator(self):
        witness, _, _ = self.make_policy_verified_witness(
            database_name="http-policy-witness.sqlite3"
        )
        api = TestClient(create_app(witness, bearer_token=BEARER))

        class BufferedResponse:
            def __init__(self, response):
                self._body = response.content
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc, traceback):
                return False
            def read(self, size=-1):
                return self._body if size < 0 else self._body[:size]

        def local_urlopen(request, timeout=5.0):
            parsed = urllib.parse.urlparse(request.full_url)
            response = api.request(
                request.get_method(),
                parsed.path + (("?" + parsed.query) if parsed.query else ""),
                content=request.data,
                headers=dict(request.header_items()),
            )
            if response.status_code >= 400:
                raise AssertionError(f"unexpected test HTTP status: {response.status_code}")
            return BufferedResponse(response)

        client = AuthorizationWitnessClient(
            "http://127.0.0.1:8790",
            BEARER,
            trusted_public_key=self.public_pem,
            expected_witness_id=WITNESS_ID,
            expected_key_id=KEY_ID,
            require_policy_validation=True,
        )
        gate = ActionAuthorizationGate(
            sample_policy(),
            trusted_context_provider=lambda *args: {"verified": {"order_id": "ORD-1"}},
            decision_witness=client.record_decision,
        )
        with patch("urllib.request.urlopen", side_effect=local_urlopen):
            allowed = gate.authorize(
                run_id="strict-http-run", call_id="strict-http-call",
                principal_id="support-agent", tenant_id="tenant-01",
                tool="lookup_order", arguments={"order_id": "ORD-1"},
            )
        self.assertEqual(allowed.decision, "ALLOW")
        self.assertEqual(allowed.witness_receipt["scheme"], POLICY_VERIFIED_DECISION)
        self.assertTrue(api.get("/v1/chain", headers={"Authorization": "Bearer " + BEARER}).json()["entries"])

if __name__ == "__main__":
    unittest.main()
