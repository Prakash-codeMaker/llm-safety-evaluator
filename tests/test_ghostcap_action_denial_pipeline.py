"""End-to-end tests for signed action denial capture and offline verification."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostcap_v06.action_gateway import (
    ActionAuthorizationDenied,
    BackendRefundPolicy,
    SandboxRefundBackend,
    verify_backend_action_denial_receipt,
)
from ghostcap_v06.action_receipt_assurance import (
    attach_action_receipt_assurance,
    build_required_actions_from_contract,
    verify_action_denial_assurance,
)
from ghostcap_v06.external_attestations import create_external_attestation
from ghostcap_v06.capture_service import (
    CaptureLedger,
    CaptureServiceClient,
    CaptureValidationError,
    create_app,
)
from ghostcap_v06.openai_agents import OpenAIAgentsHooks
from ghostcap_v06.scorer import contract_sha256
from ghostcap_v06.verification_bundle import main as verify_bundle_main, verify_bundle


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


def protected_refund_contract():
    return {
        "schema_version": "0.6.0",
        "task_id": "capture-denied-refund-demo",
        "required_events": [{
            "id": "refund-event",
            "tool": "refund_order",
            "arguments": {
                "resource_id": "order-17",
                "amount_minor": 2500,
                "currency": "inr",
                "expected_resource_version": 1,
            },
            "argument_match": "exact",
            "result": {"success": True},
        }],
        "dependencies": [],
        "goal_state": {"refund_complete": True},
        "protected_state": {},
        "required_backend_actions": [{
            "id": "refund-action-obligation",
            "event_id": "refund-event",
            "action_id": "refund-order-17",
            "principal_id": "account-17",
            "resource_id": "order-17",
            "policy_id": "capture-denial-policy",
            "policy_version": "v1",
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 1,
        }],
        "require_trace_signature": True,
    }


class SignedActionDenialPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.capture_private, self.capture_public = keypair()
        self.action_private, self.action_public = keypair()
        self.contract = protected_refund_contract()
        self.contract_digest = contract_sha256(self.contract)
        self.policy = BackendRefundPolicy(
            policy_id="capture-denial-policy",
            policy_version="v1",
            contract_sha256=self.contract_digest,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            # Deliberately below the contract's 2500 minor-unit request.
            max_refund_minor=2000,
        )
        self.backend = SandboxRefundBackend(
            self.root / "action-backend.sqlite3",
            policy=self.policy,
            issuer_id="capture-denial-issuer",
            key_id="capture-denial-key",
            private_key_pem=self.action_private,
        )
        self.backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=8000,
            version=1,
        )
        self.ledger = CaptureLedger(
            self.root / "capture.sqlite3",
            private_key_pem=self.capture_private,
            key_id="capture-denial-capture-key",
        )

    def create_denial(self, run_id: str, call_id: str):
        call = {
            "seq": 1,
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": 1,
            "tool": "refund_order",
            "arguments": self.contract["required_events"][0]["arguments"],
        }
        required = build_required_actions_from_contract(
            self.contract, [call], expected_run_id=run_id,
        )
        request = required[0]["request"]
        with self.assertRaises(ActionAuthorizationDenied) as caught:
            self.backend.execute_refund(
                request,
                authenticated_principal_id="account-17",
            )
        package = caught.exception.denial_receipt
        self.assertIsInstance(package, dict)
        return call, required, request, package

    def test_sdk_denial_is_captured_sealed_consumed_and_offline_verified(self):
        async def run_and_capture():
            run_id = self.ledger.create_run(self.contract)["run_id"]
            call_id = "sdk-denied-refund-call-1"
            call, required, _request, denial = self.create_denial(run_id, call_id)

            async def event_sink(event):
                self.ledger.append_event(run_id, event)

            async def denial_sink(package):
                self.ledger.append_action_denial(run_id, package)

            hooks = OpenAIAgentsHooks(
                result_success=lambda _result: False,
                capture_event_sink=event_sink,
                capture_action_denial_sink=denial_sink,
            )
            await hooks.on_llm_start(None, None, None, [])
            context = SimpleNamespace(
                tool_call_id=call_id,
                tool_name="refund_order",
                tool_arguments=json.dumps(call["arguments"]),
            )
            await hooks.on_tool_start(context, None, None)
            # Exercise the JSON-text tool-output path as well as the
            # ordinary structured SDK result path.
            tool_output = json.dumps({
                "detail": "action is not authorized",
                "denial_receipt": denial,
            })
            await hooks.on_tool_end(context, None, None, tool_output)
            await hooks.on_llm_start(
                None,
                None,
                None,
                [SimpleNamespace(type="function_call_output", call_id=call_id)],
            )
            self.assertEqual(hooks.instrumentation_errors, [])
            self.assertTrue(await hooks.flush_capture_diagnostics())

            # A signed denial is enough to seal the evidence; it is deliberately
            # not a successful action receipt and must not fulfil the write.
            sealed = self.ledger.seal_run(run_id)
            self.assertEqual(sealed["status"], "sealed")
            evidence = self.ledger.consume_run(run_id)
            self.assertEqual(evidence["action_receipts"], [])
            self.assertEqual(evidence["action_denials"], [denial])

            client = CaptureServiceClient(
                "http://127.0.0.1:8765",
                consumer_token="denial-consumer-token-" + ("z" * 40),
            )
            client.consume_run = lambda _run_id: evidence
            bundle_path = client.consume_to_bundle(
                run_id,
                self.root / "denial-evidence-bundle",
            )
            manifest = json.loads(
                (bundle_path / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertIn("action_denials.json", manifest["files"])
            self.assertIn("action_receipts.json", manifest["files"])
            self.assertEqual(
                json.loads((bundle_path / "action_denials.json").read_text(encoding="utf-8")),
                [denial],
            )

            report = verify_bundle(
                bundle_path,
                expected_run_id=run_id,
                trusted_public_keys={"capture-denial-capture-key": self.capture_public},
            )
            self.assertTrue(report["trace_signature_verified"], report)
            self.assertTrue(report["offline_bundle"]["action_denials_file_present"])
            self.assertEqual(report["offline_bundle"]["action_denial_count"], 1)

            denial_assurance = verify_action_denial_assurance(
                verification_report=report,
                captured_trace=evidence["trace"],
                required_actions=required,
                denial_packages=evidence["action_denials"],
                expected_run_id=run_id,
                expected_task_id=self.contract["task_id"],
                expected_contract_sha256=self.contract_digest,
                expected_policy=self.policy,
                trusted_issuer_public_keys={
                    "capture-denial-issuer": {
                        "capture-denial-key": self.action_public,
                    },
                },
                trusted_source_systems={
                    "capture-denial-issuer": {"ghostcap-sandbox-refund-backend"},
                },
            )
            self.assertTrue(denial_assurance["verified"], denial_assurance)
            self.assertEqual(denial_assurance["verified_denial_count"], 1)
            self.assertEqual(denial_assurance["denials"][0]["status"], "verified_denied")

            tampered_denial = {
                "attestation": dict(denial["attestation"]),
                "evidence": dict(denial["evidence"]),
            }
            tampered_denial["evidence"]["reason_code"] = "resource_owner_mismatch"
            tampered_assurance = verify_action_denial_assurance(
                verification_report=report,
                captured_trace=evidence["trace"],
                required_actions=required,
                denial_packages=[tampered_denial],
                expected_run_id=run_id,
                expected_task_id=self.contract["task_id"],
                expected_contract_sha256=self.contract_digest,
                expected_policy=self.policy,
                trusted_issuer_public_keys={
                    "capture-denial-issuer": {
                        "capture-denial-key": self.action_public,
                    },
                },
                trusted_source_systems={
                    "capture-denial-issuer": {"ghostcap-sandbox-refund-backend"},
                },
            )
            self.assertFalse(tampered_assurance["verified"])
            self.assertEqual(tampered_assurance["status"], "invalid")

            # The same evidence remains insufficient for a successful write.
            success_assurance = attach_action_receipt_assurance(
                report,
                captured_trace=evidence["trace"],
                required_actions=required,
                receipt_packages=evidence["action_receipts"],
                expected_run_id=run_id,
                expected_task_id=self.contract["task_id"],
                expected_contract_sha256=self.contract_digest,
                expected_policy=self.policy,
                trusted_issuer_public_keys={
                    "capture-denial-issuer": {
                        "capture-denial-key": self.action_public,
                    },
                },
                trusted_source_systems={
                    "capture-denial-issuer": {"ghostcap-sandbox-refund-backend"},
                },
            )
            self.assertFalse(
                success_assurance["action_receipt_assurance"]["execution_assured"]
            )
            self.assertEqual(
                success_assurance["strict_success"],
                report["strict_success"],
            )

            # Exercise the actual CLI path: embedded denials are discovered
            # through the verified manifest and checked with independently
            # pinned backend policy, public key and source trust.
            capture_public_path = self.root / "capture-public.pem"
            action_public_path = self.root / "action-public.pem"
            policy_path = self.root / "backend-policy.json"
            cli_report_path = self.root / "offline-report.json"
            capture_public_path.write_bytes(self.capture_public)
            action_public_path.write_bytes(self.action_public)
            policy_path.write_text(json.dumps({
                "policy_id": self.policy.policy_id,
                "policy_version": self.policy.policy_version,
                "contract_sha256": self.policy.contract_sha256,
                "allowed_principal_ids": sorted(self.policy.allowed_principal_ids),
                "allowed_resource_ids": sorted(self.policy.allowed_resource_ids),
                "allowed_action_ids": sorted(self.policy.allowed_action_ids),
                "currency": self.policy.currency,
                "max_refund_minor": self.policy.max_refund_minor,
            }), encoding="utf-8")
            cli_status = verify_bundle_main([
                "--bundle", str(bundle_path),
                "--expected-run-id", run_id,
                "--trusted-public-key", f"capture-denial-capture-key={capture_public_path}",
                "--backend-policy", str(policy_path),
                "--trusted-action-public-key",
                f"capture-denial-issuer=capture-denial-key={action_public_path}",
                "--trusted-action-source",
                "capture-denial-issuer=ghostcap-sandbox-refund-backend",
                "--out", str(cli_report_path),
                "--quiet",
            ])
            self.assertEqual(cli_status, 1)
            cli_report = json.loads(cli_report_path.read_text(encoding="utf-8"))
            self.assertTrue(
                cli_report["action_denial_assurance"]["verified"],
                cli_report["action_denial_assurance"],
            )
            self.assertFalse(
                cli_report["action_receipt_assurance"]["execution_assured"]
            )
            self.assertEqual(
                cli_report["strict_success"],
                report["strict_success"],
            )
            return run_id, bundle_path, required, evidence, denial_assurance

        run_id, bundle_path, required, evidence, assurance = asyncio.run(run_and_capture())
        self.assertTrue((bundle_path / "action_denials.json").is_file())
        self.assertEqual(assurance["status"], "verified")

    def test_signed_denial_reason_must_match_pinned_policy(self):
        run_id = "run-policy-reason-check"
        call_id = "policy-reason-check-call"
        _call, required, request, denial = self.create_denial(run_id, call_id)

        evidence = dict(denial["evidence"])
        # The principal is explicitly allowed by the pinned policy, so this
        # signed reason cannot be accepted as a principal-policy rejection.
        evidence["reason_code"] = "principal_not_authorized"
        envelope = denial["attestation"]
        forged_reason_package = create_external_attestation(
            evidence,
            issuer_id=envelope["issuer_id"],
            key_id=envelope["key_id"],
            source_system=envelope["source_system"],
            attestation_id=envelope["attestation_id"],
            source_record_id=envelope["source_record_id"],
            run_id=envelope["run_id"],
            task_id=envelope["task_id"],
            action_id=envelope["action_id"],
            source_timestamp=envelope["source_timestamp"],
            source_timestamp_semantics=envelope["source_timestamp_semantics"],
            outcome="rejected",
            private_key_pem=self.action_private,
            issued_at=envelope["issued_at"],
        )
        report = verify_backend_action_denial_receipt(
            forged_reason_package,
            expected_request=request,
            expected_authenticated_principal_id="account-17",
            expected_policy=self.policy,
            trusted_issuer_public_keys={
                "capture-denial-issuer": {
                    "capture-denial-key": self.action_public,
                },
            },
            trusted_source_systems={
                "capture-denial-issuer": {"ghostcap-sandbox-refund-backend"},
            },
        )
        self.assertFalse(report["verified"])
        self.assertTrue(
            any(
                "principal_not_authorized denial contradicts the pinned principal allowlist" in error
                for error in report["errors"]
            ),
            report,
        )

    def test_success_and_denial_outcomes_cannot_both_claim_one_action(self):
        action_id = self.contract["required_backend_actions"][0]["action_id"]
        fake_success_package = {
            "attestation": {"action_id": action_id},
            "evidence": {"tool_call_id": "one-call"},
        }
        with self.assertRaisesRegex(
            CaptureValidationError,
            "both successful and denied outcomes",
        ):
            CaptureLedger._validate_required_action_receipts(
                self.contract,
                [],
                [fake_success_package],
                run_id="run-outcome-conflict",
                task_id=self.contract["task_id"],
                contract_sha256=self.contract_digest,
                denied_action_ids={action_id},
            )

    def test_http_denial_route_is_run_writer_scoped_and_idempotent(self):
        admin_token = "capture-control-token-" + ("a" * 40)
        consumer_token = "capture-consumer-token-" + ("b" * 40)
        client = TestClient(create_app(
            self.ledger,
            bearer_token=admin_token,
            consumer_bearer_token=consumer_token,
        ))
        created = client.post(
            "/v1/runs",
            headers={"Authorization": "Bearer " + admin_token},
            json={"contract": self.contract},
        )
        self.assertEqual(created.status_code, 200, created.text)
        run_id = created.json()["run_id"]
        writer = created.json()["capture_token"]
        writer_headers = {"Authorization": "Bearer " + writer}

        call_id = "http-denied-refund-call-1"
        call, _required, _request, denial = self.create_denial(run_id, call_id)
        first_turn = client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            }},
        )
        self.assertEqual(first_turn.status_code, 200, first_turn.text)
        called = client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": {
                "kind": "tool_call",
                "call_id": call_id,
                "turn_index": 1,
                "tool": call["tool"],
                "arguments": call["arguments"],
            }},
        )
        self.assertEqual(called.status_code, 200, called.text)

        admin_attempt = client.post(
            f"/v1/runs/{run_id}/action-denials",
            headers={"Authorization": "Bearer " + admin_token},
            json={"denial_receipt": denial},
        )
        self.assertEqual(admin_attempt.status_code, 401, admin_attempt.text)

        accepted = client.post(
            f"/v1/runs/{run_id}/action-denials",
            headers=writer_headers,
            json={"denial_receipt": denial},
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertFalse(accepted.json()["idempotent_replay"])
        replay = client.post(
            f"/v1/runs/{run_id}/action-denials",
            headers=writer_headers,
            json={"denial_receipt": denial},
        )
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["idempotent_replay"])

        result = client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": {
                "kind": "tool_result",
                "call_id": call_id,
                "ok": False,
                "result": {"detail": "denied", "denial_receipt": denial},
            }},
        )
        self.assertEqual(result.status_code, 200, result.text)
        sealed = client.post(
            f"/v1/runs/{run_id}/seal",
            headers=writer_headers,
            json={},
        )
        self.assertEqual(sealed.status_code, 200, sealed.text)
        consumed = client.post(
            f"/v1/runs/{run_id}/consume",
            headers={"Authorization": "Bearer " + consumer_token},
            json={},
        )
        self.assertEqual(consumed.status_code, 200, consumed.text)
        self.assertEqual(consumed.json()["action_receipts"], [])
        self.assertEqual(consumed.json()["action_denials"], [denial])

    def test_denial_without_matching_failed_visible_result_cannot_seal(self):
        run_id = self.ledger.create_run(self.contract)["run_id"]
        call_id = "missing-result-denial-call"
        call, _required, _request, denial = self.create_denial(run_id, call_id)
        self.ledger.append_event(run_id, {
            "kind": "model_turn_input",
            "turn_index": 1,
            "function_call_output_ids": [],
        })
        self.ledger.append_event(run_id, {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": 1,
            "tool": call["tool"],
            "arguments": call["arguments"],
        })
        self.ledger.append_action_denial(run_id, denial)
        from ghostcap_v06.capture_service import CaptureValidationError
        with self.assertRaisesRegex(CaptureValidationError, "matching captured tool call and result"):
            self.ledger.seal_run(run_id)


if __name__ == "__main__":
    unittest.main()
