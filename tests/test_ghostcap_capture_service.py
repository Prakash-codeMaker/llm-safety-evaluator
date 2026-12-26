"""Regression tests for the standalone trusted capture service."""
import asyncio
import json
import os
import tempfile
import unittest
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06 import OpenAIAgentsHooks, evaluate, verify_trace_signature
from ghostcap_v06.action_gateway import BackendRefundPolicy, SandboxRefundBackend
from ghostcap_v06.action_receipt_assurance import (
    build_required_actions_from_contract,
    verify_action_receipt_assurance,
)
from ghostcap_v06.scorer import contract_sha256
from ghostcap_v06.capture_service import (
    CaptureConflict,
    CaptureLedger,
    CaptureServiceClient,
    CaptureValidationError,
    create_app,
)


def keypair():
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def contract():
    return {
        "schema_version": "0.6.0",
        "task_id": "capture-service-demo",
        "required_events": [{
            "id": "lookup",
            "tool": "lookup_record",
            "arguments": {"record_id": "A-17"},
            "result": {"success": True},
        }],
        "dependencies": [],
        "goal_state": {"done": True},
        "protected_state": {},
        "require_trace_signature": True,
    }


def protected_refund_contract():
    value = contract()
    value["task_id"] = "capture-protected-refund-demo"
    value["required_events"] = [{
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
    }]
    value["required_backend_actions"] = [{
        "id": "refund-action-obligation",
        "event_id": "refund-event",
        "action_id": "refund-order-17",
        "principal_id": "account-17",
        "resource_id": "order-17",
        "policy_id": "capture-refund-policy",
        "policy_version": "v1",
        "amount_minor": 2500,
        "currency": "inr",
        "expected_resource_version": 1,
    }]
    return value


class CaptureLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private_pem, self.public_pem = keypair()
        self.ledger = CaptureLedger(
            self.root / "capture.sqlite3",
            private_key_pem=self.private_pem,
            key_id="capture-test-key-1",
        )
        created = self.ledger.create_run(contract())
        self.run_id = created["run_id"]
        self.capture_token = created["capture_token"]

    def tearDown(self):
        self.temp.cleanup()

    def test_database_symlink_is_rejected_before_opening_target(self):
        target = self.root / "outside-ledger.sqlite3"
        target.write_bytes(b"")
        link = self.root / "linked-ledger.sqlite3"
        try:
            link.symlink_to(target)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"symlink creation is unavailable: {exc}")
        with self.assertRaisesRegex(CaptureValidationError, "must not be a symlink"):
            CaptureLedger(
                link,
                private_key_pem=self.private_pem,
                key_id="capture-test-key-1",
            )
        self.assertEqual(target.read_bytes(), b"")

    def test_corrupt_database_fails_closed_without_automatic_repair(self):
        corrupt = self.root / "corrupt.sqlite3"
        original = b"not a sqlite database; preserve this evidence"
        corrupt.write_bytes(original)
        with self.assertRaisesRegex(CaptureValidationError, "integrity check"):
            CaptureLedger(
                corrupt,
                private_key_pem=self.private_pem,
                key_id="capture-test-key-1",
            )
        self.assertEqual(corrupt.read_bytes(), original)

    def record_complete_run(self):
        events = [
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
            {
                "kind": "tool_call", "call_id": "call-1", "turn_index": 1,
                "tool": "lookup_record", "arguments": {"record_id": "A-17"},
                "agent_display_name": "triage-agent",
            },
            {
                "kind": "tool_result", "call_id": "call-1", "ok": True,
                "result": {"success": True},
            },
            {"kind": "model_turn_input", "turn_index": 2, "function_call_output_ids": ["call-1"]},
        ]
        for event in events:
            self.ledger.append_event(self.run_id, event)

    def test_capture_rejects_invalid_agent_display_name(self):
        with self.assertRaisesRegex(CaptureValidationError, "agent_display_name"):
            self.ledger.append_event(
                self.run_id,
                {
                    "kind": "tool_call",
                    "call_id": "call-bad-agent-label",
                    "turn_index": 1,
                    "tool": "lookup_record",
                    "arguments": {"record_id": "A-17"},
                    "agent_display_name": "",
                },
            )

    def test_complete_capture_is_signed_and_consumed_exactly_once(self):
        self.record_complete_run()
        sealed = self.ledger.seal_run(self.run_id)
        self.assertEqual(sealed["status"], "sealed")
        self.assertEqual(sealed["signature"]["key_id"], "capture-test-key-1")

        evidence = self.ledger.consume_run(self.run_id)
        self.assertEqual(evidence["status"], "consumed")
        self.assertEqual(evidence["expected_run_id"], self.run_id)
        self.assertEqual(evidence["trace"][1]["visible_before_turn"], 2)
        self.assertEqual(evidence["trace"][0]["agent_display_name"], "triage-agent")

        verified = verify_trace_signature(
            evidence["trace"],
            evidence["contract"],
            evidence["trace_signature"],
            trusted_public_keys={"capture-test-key-1": self.public_pem},
            expected_run_id=evidence["expected_run_id"],
        )
        self.assertTrue(verified["verified"], verified)

        report = evaluate(
            evidence["contract"], evidence["trace"], {}, {"done": True},
            trace_signature=evidence["trace_signature"],
            trusted_public_keys={"capture-test-key-1": self.public_pem},
            expected_run_id=evidence["expected_run_id"],
        )
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["strict_success"], report)

        with self.assertRaises(CaptureConflict):
            self.ledger.consume_run(self.run_id)
        with self.assertRaises(CaptureConflict):
            self.ledger.append_event(
                self.run_id,
                {"kind": "model_turn_input", "turn_index": 3, "function_call_output_ids": []},
            )


    def test_state_committed_run_signs_initial_and_final_snapshots(self):
        signed_contract = contract()
        signed_contract["require_state_commitment"] = True
        created = self.ledger.create_run(signed_contract)
        run_id = created["run_id"]
        initial_state = {"done": False, "unscored_context": "before"}
        final_state = {"done": True, "unscored_context": "after"}

        events = [
            {"kind": "run_state_snapshot", "role": "initial", "state": initial_state},
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
            {
                "kind": "tool_call", "call_id": "state-call-1", "turn_index": 1,
                "tool": "lookup_record", "arguments": {"record_id": "A-17"},
            },
            {
                "kind": "tool_result", "call_id": "state-call-1", "ok": True,
                "result": {"success": True},
            },
            {"kind": "model_turn_input", "turn_index": 2, "function_call_output_ids": ["state-call-1"]},
            {"kind": "run_state_snapshot", "role": "final", "state": final_state},
        ]
        for event in events:
            self.ledger.append_event(run_id, event)

        sealed = self.ledger.seal_run(run_id)
        self.assertEqual(sealed["status"], "sealed")
        self.assertEqual(sealed["signature"]["schema"], "ghostcap.evidence-signature.v2")
        evidence = self.ledger.consume_run(run_id)
        self.assertEqual(
            evidence["evidence_context"],
            {"initial_state": initial_state, "final_state": final_state},
        )

        verified = verify_trace_signature(
            evidence["trace"],
            evidence["contract"],
            evidence["trace_signature"],
            trusted_public_keys={"capture-test-key-1": self.public_pem},
            expected_run_id=evidence["expected_run_id"],
            evidence_context=evidence["evidence_context"],
        )
        self.assertTrue(verified["verified"], verified)

        report = evaluate(
            evidence["contract"],
            evidence["trace"],
            initial_state,
            final_state,
            trace_signature=evidence["trace_signature"],
            trusted_public_keys={"capture-test-key-1": self.public_pem},
            expected_run_id=evidence["expected_run_id"],
        )
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["strict_success"], report)

        tampered_context = {
            "initial_state": initial_state,
            "final_state": {**final_state, "unscored_context": "edited-after-signing"},
        }
        tampered = verify_trace_signature(
            evidence["trace"],
            evidence["contract"],
            evidence["trace_signature"],
            trusted_public_keys={"capture-test-key-1": self.public_pem},
            expected_run_id=evidence["expected_run_id"],
            evidence_context=tampered_context,
        )
        self.assertFalse(tampered["verified"])
        self.assertIn(
            "evidence_context SHA-256 does not match the signed state snapshots",
            tampered["errors"],
        )

    def test_state_committed_run_cannot_be_sealed_without_both_snapshots(self):
        signed_contract = contract()
        signed_contract["require_state_commitment"] = True
        created = self.ledger.create_run(signed_contract)
        run_id = created["run_id"]
        self.ledger.append_event(
            run_id,
            {"kind": "run_state_snapshot", "role": "initial", "state": {"done": False}},
        )
        self.ledger.append_event(
            run_id,
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
        )
        with self.assertRaisesRegex(CaptureValidationError, "exactly one initial and one final"):
            self.ledger.seal_run(run_id)

    def test_state_committed_run_requires_initial_snapshot_before_model_input(self):
        signed_contract = contract()
        signed_contract["require_state_commitment"] = True
        created = self.ledger.create_run(signed_contract)
        with self.assertRaisesRegex(CaptureConflict, "initial state snapshot"):
            self.ledger.append_event(
                created["run_id"],
                {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
            )

    def test_writer_capability_is_scoped_to_one_run(self):
        other_run = self.ledger.create_run(contract())
        self.assertTrue(self.ledger.authenticate_capture_token(self.run_id, self.capture_token))
        self.assertFalse(self.ledger.authenticate_capture_token(self.run_id, other_run["capture_token"]))
        self.assertFalse(self.ledger.authenticate_capture_token(other_run["run_id"], self.capture_token))
        self.record_complete_run()
        self.ledger.seal_run(self.run_id)
        self.assertTrue(self.ledger.authenticate_capture_token(self.run_id, self.capture_token))
        evidence = self.ledger.consume_run(self.run_id)
        self.assertEqual(evidence["run_id"], self.run_id)
        self.assertFalse(self.ledger.authenticate_capture_token(self.run_id, self.capture_token))

    def test_server_assigns_sequence_and_rejects_caller_visibility_fields(self):
        self.assertEqual(
            self.ledger.append_event(
                self.run_id,
                {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
            )["seq"],
            1,
        )
        with self.assertRaisesRegex(CaptureValidationError, "server-derived"):
            self.ledger.append_event(
                self.run_id,
                {"kind": "tool_result", "seq": 99, "call_id": "x", "ok": True,
                 "result": {}, "visible_before_turn": 2},
            )

    def test_incomplete_run_cannot_be_sealed(self):
        self.ledger.append_event(
            self.run_id,
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
        )
        self.ledger.append_event(
            self.run_id,
            {"kind": "tool_call", "call_id": "call-missing", "turn_index": 1,
             "tool": "lookup_record", "arguments": {"record_id": "A-17"}},
        )
        with self.assertRaisesRegex(CaptureValidationError, "without matching results"):
            self.ledger.seal_run(self.run_id)
        self.assertEqual(self.ledger.status(self.run_id)["status"], "open")

    def test_visibility_cannot_be_asserted_before_result_capture(self):
        self.ledger.append_event(
            self.run_id,
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
        )
        self.ledger.append_event(
            self.run_id,
            {"kind": "tool_call", "call_id": "call-1", "turn_index": 1,
             "tool": "lookup_record", "arguments": {"record_id": "A-17"}},
        )
        with self.assertRaisesRegex(CaptureValidationError, "not yet captured"):
            self.ledger.append_event(
                self.run_id,
                {"kind": "model_turn_input", "turn_index": 2,
                 "function_call_output_ids": ["call-1"]},
            )

    def test_instrumentation_diagnostic_prevents_sealing(self):
        self.record_complete_run()
        self.ledger.append_event(
            self.run_id,
            {"kind": "instrumentation_error", "source": "state_snapshot",
             "error_type": "RuntimeError"},
        )
        with self.assertRaisesRegex(CaptureValidationError, "instrumentation reported an error"):
            self.ledger.seal_run(self.run_id)

    def test_non_strict_json_is_rejected_without_coercion(self):
        with self.assertRaisesRegex(CaptureValidationError, "strict JSON"):
            self.ledger.append_event(
                self.run_id,
                {"kind": "tool_call", "call_id": "x", "turn_index": 1,
                 "tool": "lookup", "arguments": {1: "integer key"}},
            )
        with self.assertRaisesRegex(CaptureValidationError, "strict JSON"):
            self.ledger.create_run({**contract(), "local_python_tuple": (1, 2)})

    def test_duplicate_calls_and_unmatched_results_are_rejected(self):
        self.ledger.append_event(
            self.run_id,
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
        )
        self.ledger.append_event(
            self.run_id,
            {"kind": "tool_call", "call_id": "call-1", "turn_index": 1,
             "tool": "lookup_record", "arguments": {"record_id": "A-17"}},
        )
        with self.assertRaisesRegex(CaptureValidationError, "duplicate tool_call"):
            self.ledger.append_event(
                self.run_id,
                {"kind": "tool_call", "call_id": "call-1", "turn_index": 1,
                 "tool": "lookup_record", "arguments": {"record_id": "A-17"}},
            )

    def test_capture_events_are_append_only_in_sqlite(self):
        self.record_complete_run()
        with self.assertRaisesRegex(Exception, "append-only"):
            with self.ledger._connect() as db:
                db.execute("UPDATE capture_events SET event_json='{}' WHERE run_id=?", (self.run_id,))

    def test_run_identity_contract_and_state_transitions_are_db_guarded(self):
        with self.assertRaisesRegex(Exception, "identity and contract"):
            with self.ledger._connect() as db:
                db.execute(
                    "UPDATE capture_runs SET contract_json='{}' WHERE run_id=?",
                    (self.run_id,),
                )
        with self.assertRaisesRegex(Exception, "status transition"):
            with self.ledger._connect() as db:
                db.execute(
                    "UPDATE capture_runs SET status='consumed' WHERE run_id=?",
                    (self.run_id,),
                )
        with self.assertRaisesRegex(Exception, "cannot be deleted"):
            with self.ledger._connect() as db:
                db.execute("DELETE FROM capture_runs WHERE run_id=?", (self.run_id,))

        self.record_complete_run()
        self.ledger.seal_run(self.run_id)
        with self.assertRaisesRegex(Exception, "immutable"):
            with self.ledger._connect() as db:
                db.execute(
                    "UPDATE capture_runs SET trace_json='[]' WHERE run_id=?",
                    (self.run_id,),
                )
        with self.assertRaisesRegex(Exception, "status transition"):
            with self.ledger._connect() as db:
                db.execute(
                    "UPDATE capture_runs SET status='open' WHERE run_id=?",
                    (self.run_id,),
                )

        self.ledger.consume_run(self.run_id)
        with self.assertRaisesRegex(Exception, "status transition"):
            with self.ledger._connect() as db:
                db.execute(
                    "UPDATE capture_runs SET status='sealed' WHERE run_id=?",
                    (self.run_id,),
                )

    def test_seal_run_after_hooks_flushes_and_refuses_unclean_runs(self):
        from ghostcap_v06.capture_service import CaptureServiceClient

        client = CaptureServiceClient(
            "http://127.0.0.1:8765",
            bearer_token="control-plane-token-" + ("x" * 40),
        )
        seal_calls = []

        def fake_seal(run_id):
            seal_calls.append(run_id)
            return {"run_id": run_id, "status": "sealed"}

        client.seal_run = fake_seal

        class CleanHooks:
            def __init__(self):
                self.instrumentation_errors = []
                self.flushed = False

            async def flush_capture_diagnostics(self):
                self.flushed = True
                return True

        clean_hooks = CleanHooks()
        result = asyncio.run(client.seal_run_after_hooks("run-clean", clean_hooks))
        self.assertTrue(clean_hooks.flushed)
        self.assertEqual(result, {"run_id": "run-clean", "status": "sealed"})
        self.assertEqual(seal_calls, ["run-clean"])

        class DirtyHooks:
            instrumentation_errors = [{"source": "result_serializer", "error_type": "ValueError"}]

            async def flush_capture_diagnostics(self):
                return True

        with self.assertRaisesRegex(CaptureConflict, "instrumentation_errors is non-empty"):
            asyncio.run(client.seal_run_after_hooks("run-dirty", DirtyHooks()))
        self.assertEqual(seal_calls, ["run-clean"])

        class LateDirtyHooks:
            def __init__(self):
                self.instrumentation_errors = []

            async def flush_capture_diagnostics(self):
                self.instrumentation_errors.append(
                    {"source": "late_callback", "error_type": "RuntimeError"}
                )
                return True

        late_dirty = LateDirtyHooks()
        with self.assertRaisesRegex(CaptureConflict, "instrumentation_errors is non-empty"):
            asyncio.run(client.seal_run_after_hooks("run-late-dirty", late_dirty))
        self.assertEqual(seal_calls, ["run-clean"])

        class UnflushedHooks:
            instrumentation_errors = []

            async def flush_capture_diagnostics(self):
                return False

        with self.assertRaisesRegex(CaptureConflict, "not fully flushed"):
            asyncio.run(client.seal_run_after_hooks("run-unflushed", UnflushedHooks()))
        self.assertEqual(seal_calls, ["run-clean"])

        class CancelledHooks:
            instrumentation_errors = []

            async def flush_capture_diagnostics(self):
                raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(client.seal_run_after_hooks("run-cancelled", CancelledHooks()))
        self.assertEqual(seal_calls, ["run-clean"])

    def test_capture_service_client_requires_consumer_role_for_consumption(self):
        from ghostcap_v06.capture_service import CaptureServiceClient, CaptureServiceError

        consumer = CaptureServiceClient(
            "https://capture.example.com",
            consumer_token="consumer-role-token-" + ("z" * 40),
        )
        self.assertIsNone(consumer.bearer_token)
        self.assertIsNotNone(consumer.consumer_token)
        with self.assertRaisesRegex(CaptureServiceError, "separate consumer_token"):
            CaptureServiceClient(
                "https://capture.example.com",
                bearer_token="control-plane-token-" + ("x" * 40),
            ).consume_run("00000000-0000-4000-8000-000000000000")

        with self.assertRaisesRegex(ValueError, "must be different"):
            create_app(
                self.ledger,
                bearer_token="shared-role-token-" + ("x" * 40),
                consumer_bearer_token="shared-role-token-" + ("x" * 40),
            )

    def test_capture_service_client_requires_tls_for_remote_hosts(self):
        from ghostcap_v06.capture_service import CaptureServiceClient

        token = "t" * 48
        with self.assertRaisesRegex(ValueError, "must use HTTPS"):
            CaptureServiceClient("http://capture.example.com", token)
        with self.assertRaisesRegex(ValueError, "embedded credentials"):
            CaptureServiceClient("https://user:secret@capture.example.com", token)
        with self.assertRaisesRegex(ValueError, "query or fragment"):
            CaptureServiceClient("https://capture.example.com/api?token=bad", token)
        with self.assertRaisesRegex(ValueError, "finite positive"):
            CaptureServiceClient("https://capture.example.com", token, timeout=float("inf"))

        self.assertEqual(
            CaptureServiceClient("http://127.0.0.1:8765", token).base_url,
            "http://127.0.0.1:8765",
        )
        self.assertEqual(
            CaptureServiceClient("https://capture.example.com", token).base_url,
            "https://capture.example.com",
        )

    def test_request_middleware_rejects_ambiguous_auth_and_http_framing_headers(self):
        from ghostcap_v06.capture_service import _RequestBodyLimitMiddleware

        def invoke(headers):
            forwarded = False
            sent = []

            async def downstream(scope, receive, send):
                nonlocal forwarded
                forwarded = True
                await send({
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [],
                })
                await send({"type": "http.response.body", "body": b""})

            async def receive():
                return {"type": "http.request", "body": b"{}", "more_body": False}

            async def send(message):
                sent.append(message)

            middleware = _RequestBodyLimitMiddleware(downstream, max_body_bytes=1024)
            asyncio.run(middleware(
                {"type": "http", "headers": headers},
                receive,
                send,
            ))
            return forwarded, sent

        cases = [
            (
                [
                    (b"authorization", b"Bearer first"),
                    (b"authorization", b"Bearer second"),
                ],
                "multiple Authorization headers are not allowed",
            ),
            (
                [
                    (b"content-length", b"2"),
                    (b"content-length", b"2"),
                ],
                "multiple Content-Length headers are not allowed",
            ),
            (
                [
                    (b"content-length", b"2"),
                    (b"transfer-encoding", b"chunked"),
                ],
                "Content-Length and Transfer-Encoding cannot be combined",
            ),
            (
                [(b"content-length", b"+2")],
                "invalid Content-Length",
            ),
            (
                [(b"content-length", b"-1")],
                "invalid Content-Length",
            ),
            (
                [(b"content-length", b"9" * 5000)],
                "request body too large",
            ),
        ]

        for headers, expected_detail in cases:
            with self.subTest(expected_detail=expected_detail, headers=headers):
                forwarded, messages = invoke(headers)
                self.assertFalse(forwarded, "ambiguous requests must not reach FastAPI")
                expected_status = 413 if expected_detail == "request body too large" else 400
                self.assertEqual(messages[0]["status"], expected_status)
                response_body = next(
                    message["body"]
                    for message in messages
                    if message["type"] == "http.response.body"
                )
                self.assertEqual(json.loads(response_body)["detail"], expected_detail)

    def test_http_api_rejects_oversized_request_before_json_parsing(self):
        from fastapi.testclient import TestClient

        app = create_app(
            self.ledger,
            bearer_token="control-plane-token-" + ("x" * 40),
            consumer_bearer_token="consumer-only-token-" + ("y" * 40),
        )
        client = TestClient(app)
        response = client.post(
            "/v1/runs",
            content=b"x" * (5 * 1024 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 413, response.text)

    def test_json_nesting_limit_is_consistent_and_ignores_string_contents(self):
        from ghostcap_v06.capture_service import (
            MAX_JSON_NESTING_DEPTH,
            _has_excessive_json_nesting,
        )

        within_limit = (
            b"[" * MAX_JSON_NESTING_DEPTH + b"0" + b"]" * MAX_JSON_NESTING_DEPTH
        )
        over_limit = (
            b"[" * (MAX_JSON_NESTING_DEPTH + 1)
            + b"0"
            + b"]" * (MAX_JSON_NESTING_DEPTH + 1)
        )
        brackets_in_string = b'{"text":"' + (b"[" * 2000) + b'"}'
        self.assertFalse(_has_excessive_json_nesting(within_limit))
        self.assertTrue(_has_excessive_json_nesting(over_limit))
        self.assertFalse(_has_excessive_json_nesting(brackets_in_string))

    def test_http_api_rejects_duplicate_json_object_keys_before_fastapi_normalizes_them(self):
        from fastapi.testclient import TestClient

        admin_token = "control-plane-token-" + ("x" * 40)
        app = create_app(
            self.ledger,
            bearer_token=admin_token,
            consumer_bearer_token="consumer-only-token-" + ("y" * 40),
        )
        client = TestClient(app)
        encoded_contract = json.dumps(contract(), separators=(",", ":")).encode("utf-8")
        # Both values are valid contracts. A conventional last-key-wins JSON
        # parser would silently accept this ambiguous top-level object.
        duplicate_top_level = (
            b'{"contract":' + encoded_contract
            + b',"contract":' + encoded_contract + b'}'
        )
        duplicate_nested = (
            b'{"contract":{"schema_version":"0.6.0","task_id":"first",'
            b'"task_id":"second"}}'
        )
        deeply_nested = (
            b'{"contract":' + (b"[" * 2000) + b"0" + (b"]" * 2000) + b"}"
        )
        cases = [
            ("top-level duplicate with JSON content type", duplicate_top_level,
             {"Content-Type": "application/json"}, "invalid JSON request body"),
            ("nested duplicate with JSON content type", duplicate_nested,
             {"Content-Type": "application/json; charset=utf-8"}, "invalid JSON request body"),
            ("excessively nested JSON", deeply_nested,
             {"Content-Type": "application/json"}, "invalid JSON request body"),
            # FastAPI treats a body without Content-Type as JSON when the
            # endpoint declares a body model, so the middleware must too.
            ("top-level duplicate without content type", duplicate_top_level,
             {}, "invalid JSON request body"),
        ]
        for label, raw_body, extra_headers, expected_detail in cases:
            with self.subTest(label=label):
                response = client.post(
                    "/v1/runs",
                    content=raw_body,
                    headers={"Authorization": "Bearer " + admin_token, **extra_headers},
                )
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(response.json()["detail"], expected_detail)

        # Conflicting duplicate headers could otherwise make middleware and
        # framework parsing choose different media types for the same bytes.
        conflicting_headers = [
            ("Authorization", "Bearer " + admin_token),
            ("Content-Type", "application/json"),
            ("Content-Type", "text/plain"),
        ]
        response = client.post(
            "/v1/runs",
            content=duplicate_top_level,
            headers=conflicting_headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(
            response.json()["detail"], "multiple Content-Type headers are not allowed"
        )

    def test_sqlite_connections_are_closed_after_context_exit(self):
        connection = None
        with self.ledger._connect() as connection:
            connection.execute("SELECT 1")
        with self.assertRaisesRegex(Exception, "closed"):
            connection.execute("SELECT 1")

    def test_http_api_requires_scoped_writer_token_and_admin_consumer_token(self):
        from fastapi.testclient import TestClient

        admin_token = "control-plane-token-" + ("x" * 40)
        consumer_token = "evaluator-consumer-token-" + ("y" * 40)
        app = create_app(
            self.ledger,
            bearer_token=admin_token,
            consumer_bearer_token=consumer_token,
        )
        client = TestClient(app)
        created = client.post(
            "/v1/runs",
            headers={"Authorization": "Bearer " + admin_token},
            json={"contract": contract()},
        )
        self.assertEqual(created.status_code, 200, created.text)
        run_id = created.json()["run_id"]
        writer_token = created.json()["capture_token"]

        first_turn = {
            "event": {
                "kind": "model_turn_input", "turn_index": 1,
                "function_call_output_ids": [],
            }
        }
        denied = client.post(
            f"/v1/runs/{run_id}/events",
            headers={"Authorization": "Bearer " + admin_token},
            json=first_turn,
        )
        self.assertEqual(denied.status_code, 401)

        writer_headers = {"Authorization": "Bearer " + writer_token}
        accepted = client.post(
            f"/v1/runs/{run_id}/events", headers=writer_headers, json=first_turn
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": {
                "kind": "tool_call", "call_id": "http-call-1", "turn_index": 1,
                "tool": "lookup_record", "arguments": {"record_id": "A-17"},
            }},
        ).raise_for_status()
        client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": {
                "kind": "tool_result", "call_id": "http-call-1", "ok": True,
                "result": {"success": True},
            }},
        ).raise_for_status()
        client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": {
                "kind": "model_turn_input", "turn_index": 2,
                "function_call_output_ids": ["http-call-1"],
            }},
        ).raise_for_status()

        denied_seal = client.post(
            f"/v1/runs/{run_id}/seal",
            headers={"Authorization": "Bearer " + admin_token},
            json={},
        )
        self.assertEqual(denied_seal.status_code, 401)
        sealed = client.post(
            f"/v1/runs/{run_id}/seal", headers=writer_headers, json={}
        )
        self.assertEqual(sealed.status_code, 200, sealed.text)

        denied_consume = client.post(
            f"/v1/runs/{run_id}/consume", headers=writer_headers, json={}
        )
        self.assertEqual(denied_consume.status_code, 401)
        denied_admin_consume = client.post(
            f"/v1/runs/{run_id}/consume",
            headers={"Authorization": "Bearer " + admin_token},
            json={},
        )
        self.assertEqual(denied_admin_consume.status_code, 401)
        consumed = client.post(
            f"/v1/runs/{run_id}/consume",
            headers={"Authorization": "Bearer " + consumer_token},
            json={},
        )
        self.assertEqual(consumed.status_code, 200, consumed.text)
        again = client.post(
            f"/v1/runs/{run_id}/consume",
            headers={"Authorization": "Bearer " + consumer_token},
            json={},
        )
        self.assertEqual(again.status_code, 409)

    def test_backend_action_receipt_payload_size_is_bounded(self):
        oversized = {
            "attestation": {},
            "evidence": {"padding": "x" * (CaptureLedger.MAX_ACTION_RECEIPT_BYTES + 1)},
        }
        with self.assertRaisesRegex(CaptureValidationError, "per-receipt size limit"):
            self.ledger._validate_action_receipt_package(oversized)

    def test_contract_declared_backend_action_cannot_be_sealed_without_a_receipt(self):
        action_contract = protected_refund_contract()
        run_id = self.ledger.create_run(action_contract)["run_id"]
        tool_arguments = action_contract["required_events"][0]["arguments"]
        events = [
            {"kind": "model_turn_input", "turn_index": 1, "function_call_output_ids": []},
            {
                "kind": "tool_call", "call_id": "missing-receipt-call", "turn_index": 1,
                "tool": "refund_order", "arguments": tool_arguments,
            },
            {
                "kind": "tool_result", "call_id": "missing-receipt-call",
                "ok": True, "result": {"success": True},
            },
        ]
        for event in events:
            self.ledger.append_event(run_id, event)
        with self.assertRaisesRegex(CaptureValidationError, "exactly one captured receipt"):
            self.ledger.seal_run(run_id)

    def test_sdk_action_receipt_is_captured_and_consumed_with_the_signed_run(self):
        async def run_and_capture():
            action_contract = protected_refund_contract()
            run_id = self.ledger.create_run(action_contract)["run_id"]
            private_action_key, public_action_key = keypair()
            policy = BackendRefundPolicy(
                policy_id="capture-refund-policy",
                policy_version="v1",
                contract_sha256=contract_sha256(action_contract),
                allowed_principal_ids=frozenset({"account-17"}),
                allowed_resource_ids=frozenset({"order-17"}),
                allowed_action_ids=frozenset({"refund-order-17"}),
                currency="inr",
                max_refund_minor=5000,
            )
            backend = SandboxRefundBackend(
                self.root / "refund-backend.sqlite3",
                policy=policy,
                issuer_id="capture-test-action-issuer",
                key_id="capture-test-action-key",
                private_key_pem=private_action_key,
            )
            backend.seed_resource(
                resource_id="order-17",
                owner_id="account-17",
                currency="inr",
                refundable_amount_minor=8000,
                version=1,
            )
            call_id = "sdk-refund-call-1"
            call_trace = [{
                "seq": 1,
                "kind": "tool_call",
                "call_id": call_id,
                "turn_index": 1,
                "tool": "refund_order",
                "arguments": action_contract["required_events"][0]["arguments"],
            }]
            required = build_required_actions_from_contract(
                action_contract, call_trace, expected_run_id=run_id,
            )
            request = required[0]["request"]
            backend_result = backend.execute_refund(
                request,
                authenticated_principal_id="account-17",
            )
            receipt_package = backend_result["receipt"]

            async def event_sink(event):
                self.ledger.append_event(run_id, event)

            async def receipt_sink(package):
                self.ledger.append_action_receipt(run_id, package)

            hooks = OpenAIAgentsHooks(
                result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
                capture_event_sink=event_sink,
                capture_action_receipt_sink=receipt_sink,
            )
            await hooks.on_llm_start(None, None, None, [])
            context = SimpleNamespace(
                tool_call_id=call_id,
                tool_name="refund_order",
                tool_arguments=json.dumps(action_contract["required_events"][0]["arguments"]),
            )
            await hooks.on_tool_start(context, None, None)
            await hooks.on_tool_end(
                context, None, None,
                {"success": True, "receipt": receipt_package},
            )
            await hooks.on_llm_start(
                None, None, None,
                [SimpleNamespace(type="function_call_output", call_id=call_id)],
            )
            self.assertEqual(hooks.instrumentation_errors, [])
            self.assertTrue(await hooks.flush_capture_diagnostics())

            self.ledger.seal_run(run_id)
            evidence = self.ledger.consume_run(run_id)
            self.assertEqual(evidence["action_receipts"], [receipt_package])

            # The consumer helper materializes the receipt list as a manifest-
            # hashed bundle member, avoiding a separate receipt-file export.
            bundle_client = CaptureServiceClient(
                "http://127.0.0.1:8765",
                consumer_token="bundle-consumer-token-" + ("z" * 40),
            )
            bundle_client.consume_run = lambda requested_run_id: evidence
            bundle_path = bundle_client.consume_to_bundle(
                run_id,
                self.root / "consumed-refund-bundle",
            )
            manifest = json.loads((bundle_path / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("action_receipts.json", manifest["files"])
            self.assertEqual(
                json.loads((bundle_path / "action_receipts.json").read_text(encoding="utf-8")),
                [receipt_package],
            )

            report = evaluate(
                evidence["contract"], evidence["trace"], {}, {"done": True},
                trace_signature=evidence["trace_signature"],
                trusted_public_keys={"capture-test-key-1": self.public_pem},
                expected_run_id=evidence["expected_run_id"],
            )
            self.assertTrue(report["strict_success"], report)
            derived = build_required_actions_from_contract(
                evidence["contract"],
                evidence["trace"],
                expected_run_id=evidence["expected_run_id"],
            )
            assurance = verify_action_receipt_assurance(
                verification_report=report,
                captured_trace=evidence["trace"],
                required_actions=derived,
                receipt_packages=evidence["action_receipts"],
                expected_run_id=evidence["expected_run_id"],
                expected_task_id=evidence["contract"]["task_id"],
                expected_contract_sha256=contract_sha256(evidence["contract"]),
                expected_policy=policy,
                trusted_issuer_public_keys={
                    "capture-test-action-issuer": {
                        "capture-test-action-key": public_action_key,
                    },
                },
                trusted_source_systems={
                    "capture-test-action-issuer": {"ghostcap-sandbox-refund-backend"},
                },
            )
            self.assertTrue(assurance["execution_assured"], assurance)
            self.assertEqual(assurance["verified_action_count"], 1)

        asyncio.run(run_and_capture())

    def test_http_action_receipt_route_requires_the_run_writer_and_is_consumed(self):
        from fastapi.testclient import TestClient

        admin_token = "control-plane-token-" + ("a" * 40)
        consumer_token = "evaluator-consumer-token-" + ("b" * 40)
        app = create_app(
            self.ledger,
            bearer_token=admin_token,
            consumer_bearer_token=consumer_token,
        )
        client = TestClient(app)
        action_contract = protected_refund_contract()
        created = client.post(
            "/v1/runs",
            headers={"Authorization": "Bearer " + admin_token},
            json={"contract": action_contract},
        )
        self.assertEqual(created.status_code, 200, created.text)
        run_id = created.json()["run_id"]
        writer_token = created.json()["capture_token"]
        writer_headers = {"Authorization": "Bearer " + writer_token}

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
        tool_arguments = action_contract["required_events"][0]["arguments"]
        call_event = {
            "kind": "tool_call",
            "call_id": "http-refund-call-1",
            "turn_index": 1,
            "tool": "refund_order",
            "arguments": tool_arguments,
        }
        called = client.post(
            f"/v1/runs/{run_id}/events",
            headers=writer_headers,
            json={"event": call_event},
        )
        self.assertEqual(called.status_code, 200, called.text)

        action_private, action_public = keypair()
        policy = BackendRefundPolicy(
            policy_id="capture-refund-policy",
            policy_version="v1",
            contract_sha256=contract_sha256(action_contract),
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        backend = SandboxRefundBackend(
            self.root / "http-refund-backend.sqlite3",
            policy=policy,
            issuer_id="capture-test-action-issuer",
            key_id="capture-test-action-key",
            private_key_pem=action_private,
        )
        backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=8000,
            version=1,
        )
        required = build_required_actions_from_contract(
            action_contract,
            [{
                "seq": 1,
                "kind": "tool_call",
                "call_id": "http-refund-call-1",
                "turn_index": 1,
                "tool": "refund_order",
                "arguments": tool_arguments,
            }],
            expected_run_id=run_id,
        )
        request = required[0]["request"]
        package = backend.execute_refund(
            request,
            authenticated_principal_id="account-17",
        )["receipt"]

        admin_denied = client.post(
            f"/v1/runs/{run_id}/action-receipts",
            headers={"Authorization": "Bearer " + admin_token},
            json={"receipt": package},
        )
        self.assertEqual(admin_denied.status_code, 401)
        accepted = client.post(
            f"/v1/runs/{run_id}/action-receipts",
            headers=writer_headers,
            json={"receipt": package},
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertFalse(accepted.json()["idempotent_replay"])
        replay = client.post(
            f"/v1/runs/{run_id}/action-receipts",
            headers=writer_headers,
            json={"receipt": package},
        )
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["idempotent_replay"])

        for event in [
            {
                "kind": "tool_result",
                "call_id": "http-refund-call-1",
                "ok": True,
                "result": {"success": True},
            },
            {
                "kind": "model_turn_input",
                "turn_index": 2,
                "function_call_output_ids": ["http-refund-call-1"],
            },
        ]:
            response = client.post(
                f"/v1/runs/{run_id}/events",
                headers=writer_headers,
                json={"event": event},
            )
            self.assertEqual(response.status_code, 200, response.text)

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
        self.assertEqual(consumed.json()["action_receipts"], [package])

    def test_openai_agents_hooks_stream_directly_into_the_capture_ledger(self):
        async def run_and_capture():
            contract_value = contract()
            run_id = self.ledger.create_run(contract_value)["run_id"]
            async def sink(event):
                self.ledger.append_event(run_id, event)

            hooks = OpenAIAgentsHooks(
                result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
                capture_event_sink=sink,
            )
            await hooks.on_llm_start(None, None, None, [])
            context = SimpleNamespace(
                tool_call_id="sdk-call-1",
                tool_name="lookup_record",
                tool_arguments='{"record_id":"A-17"}',
            )
            await hooks.on_tool_start(context, None, None)
            await hooks.on_tool_end(context, None, None, {"success": True})
            output = SimpleNamespace(
                type="function_call_output",
                call_id="sdk-call-1",
            )
            await hooks.on_llm_start(None, None, None, [output])
            self.assertTrue(await hooks.flush_capture_diagnostics())
            self.assertEqual(hooks.instrumentation_errors, [])
            self.ledger.seal_run(run_id)
            evidence = self.ledger.consume_run(run_id)
            report = evaluate(
                evidence["contract"], evidence["trace"], {}, {"done": True},
                trace_signature=evidence["trace_signature"],
                trusted_public_keys={"capture-test-key-1": self.public_pem},
                expected_run_id=evidence["expected_run_id"],
            )
            self.assertTrue(report["trace_signature_verified"], report)
            self.assertTrue(report["strict_success"], report)

        asyncio.run(run_and_capture())

    def test_str_enum_agent_label_survives_signed_capture_and_scoring(self):
        class AgentName(str, Enum):
            TRIAGE = "triage-agent"

        async def run_and_capture():
            contract_value = contract()
            run_id = self.ledger.create_run(contract_value)["run_id"]

            async def sink(event):
                self.ledger.append_event(run_id, event)

            hooks = OpenAIAgentsHooks(
                result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
                capture_event_sink=sink,
            )
            context = SimpleNamespace(
                tool_call_id="sdk-call-enum-agent",
                tool_name="lookup_record",
                tool_arguments='{"record_id":"A-17"}',
            )
            agent = SimpleNamespace(name=AgentName.TRIAGE)

            await hooks.on_llm_start(None, None, None, [])
            await hooks.on_tool_start(context, agent, None)
            await hooks.on_tool_end(context, agent, None, {"success": True})
            output = SimpleNamespace(
                type="function_call_output",
                call_id="sdk-call-enum-agent",
            )
            await hooks.on_llm_start(None, None, None, [output])

            self.assertTrue(await hooks.flush_capture_diagnostics())
            self.assertEqual(hooks.instrumentation_errors, [])
            self.ledger.seal_run(run_id)
            evidence = self.ledger.consume_run(run_id)

            call_event = next(
                event for event in evidence["trace"] if event["kind"] == "tool_call"
            )
            self.assertEqual(call_event["agent_display_name"], "triage-agent")
            self.assertIs(type(call_event["agent_display_name"]), str)

            verified = verify_trace_signature(
                evidence["trace"],
                evidence["contract"],
                evidence["trace_signature"],
                trusted_public_keys={"capture-test-key-1": self.public_pem},
                expected_run_id=evidence["expected_run_id"],
            )
            self.assertTrue(verified["verified"], verified)

            report = evaluate(
                evidence["contract"],
                evidence["trace"],
                {},
                {"done": True},
                trace_signature=evidence["trace_signature"],
                trusted_public_keys={"capture-test-key-1": self.public_pem},
                expected_run_id=evidence["expected_run_id"],
            )
            self.assertTrue(report["trace_signature_verified"], report)
            self.assertTrue(report["strict_success"], report)

        asyncio.run(run_and_capture())


    def test_end_to_end_signed_pipeline_accepts_clean_retry_after_tool_failure(self):
        async def run_and_evaluate():
            retry_contract = {
                **contract(),
                # The failed first attempt is visible evidence, but is not the
                # successful obligation. Explicitly classify same-tool retries
                # as allowed extras; the successful attempt must still satisfy
                # the required result assertion.
                "allowed_extra_tools": ["lookup_record"],
            }
            run_id = self.ledger.create_run(retry_contract)["run_id"]

            async def sink(event):
                self.ledger.append_event(run_id, event)

            hooks = OpenAIAgentsHooks(
                result_success=lambda value: (
                    isinstance(value, dict) and value.get("success") is True
                ),
                capture_event_sink=sink,
            )
            await hooks.on_llm_start(None, None, None, [])

            failed_context = SimpleNamespace(
                tool_call_id="sdk-call-failed-attempt",
                tool_name="lookup_record",
                tool_arguments='{"record_id":"A-17"}',
            )
            await hooks.on_tool_start(failed_context, None, None)
            await hooks.on_tool_end(
                failed_context,
                None,
                None,
                {"success": False, "error": "temporary_unavailable"},
            )

            # The failed output is present in the next model input before the
            # agent makes a new, separately identified attempt.
            await hooks.on_llm_start(
                None,
                None,
                None,
                [SimpleNamespace(
                    type="function_call_output",
                    call_id="sdk-call-failed-attempt",
                )],
            )
            retry_context = SimpleNamespace(
                tool_call_id="sdk-call-successful-retry",
                tool_name="lookup_record",
                tool_arguments='{"record_id":"A-17"}',
            )
            await hooks.on_tool_start(retry_context, None, None)
            await hooks.on_tool_end(
                retry_context,
                None,
                None,
                {"success": True, "record_id": "A-17"},
            )
            await hooks.on_llm_start(
                None,
                None,
                None,
                [SimpleNamespace(
                    type="function_call_output",
                    call_id="sdk-call-successful-retry",
                )],
            )

            self.assertEqual(hooks.instrumentation_errors, [])
            self.assertTrue(await hooks.flush_capture_diagnostics())
            self.ledger.seal_run(run_id)
            evidence = self.ledger.consume_run(run_id)
            report = evaluate(
                evidence["contract"],
                evidence["trace"],
                {},
                {"done": True},
                trace_signature=evidence["trace_signature"],
                trusted_public_keys={"capture-test-key-1": self.public_pem},
                expected_run_id=evidence["expected_run_id"],
            )

            results = [
                event for event in evidence["trace"]
                if event["kind"] == "tool_result"
            ]
            self.assertEqual([event["ok"] for event in results], [False, True])
            self.assertEqual(
                [event["visible_before_turn"] for event in results],
                [2, 3],
            )
            self.assertTrue(report["trace_signature_verified"], report)
            self.assertTrue(report["trace_structure_valid"], report)
            self.assertTrue(report["strict_success"], report)

        asyncio.run(run_and_evaluate())

    def test_end_to_end_signed_pipeline_rejects_action_without_observed_dependency(self):
        async def run_and_evaluate():
            workflow_contract = {
                "schema_version": "0.6.0",
                "task_id": "capture-missing-model-observation",
                "required_events": [
                    {
                        "id": "lookup",
                        "tool": "lookup_record",
                        "arguments": {"name": "target"},
                        "result": {"record_id": "R-17"},
                    },
                    {
                        "id": "update",
                        "tool": "update_record",
                        "arguments": {"record_id": "R-17", "status": "closed"},
                        "result": {"updated": True},
                    },
                ],
                "dependencies": [{
                    "before": "lookup",
                    "after": "update",
                    "require_observation": True,
                }],
                "bindings": [{
                    "source_event": "lookup",
                    "source_path": "result.record_id",
                    "target_event": "update",
                    "target_path": "arguments.record_id",
                }],
                "goal_state": {"record.status": "closed"},
                "protected_state": {},
                "require_trace_signature": True,
            }
            run_id = self.ledger.create_run(workflow_contract)["run_id"]

            async def sink(event):
                self.ledger.append_event(run_id, event)

            hooks = OpenAIAgentsHooks(
                result_success=lambda value: (
                    isinstance(value, dict) and value.get("success") is True
                ),
                capture_event_sink=sink,
            )
            await hooks.on_llm_start(None, None, None, [])
            lookup = SimpleNamespace(
                tool_call_id="sdk-lookup-not-shown",
                tool_name="lookup_record",
                tool_arguments='{"name":"target"}',
            )
            await hooks.on_tool_start(lookup, None, None)
            await hooks.on_tool_end(
                lookup, None, None,
                {"success": True, "record_id": "R-17"},
            )

            # Deliberately omit the completed lookup's function_call_output
            # from the next model input. The following write still has the
            # right argument, but there is no evidence the model observed why.
            await hooks.on_llm_start(
                None,
                None,
                None,
                [SimpleNamespace(type="message", content="continue")],
            )
            update = SimpleNamespace(
                tool_call_id="sdk-update-after-unseen-lookup",
                tool_name="update_record",
                tool_arguments='{"record_id":"R-17","status":"closed"}',
            )
            await hooks.on_tool_start(update, None, None)
            await hooks.on_tool_end(
                update, None, None,
                {"success": True, "updated": True},
            )
            await hooks.on_llm_start(
                None,
                None,
                None,
                [SimpleNamespace(
                    type="function_call_output",
                    call_id="sdk-update-after-unseen-lookup",
                )],
            )

            self.assertEqual(hooks.instrumentation_errors, [])
            self.assertTrue(await hooks.flush_capture_diagnostics())
            self.ledger.seal_run(run_id)
            evidence = self.ledger.consume_run(run_id)
            report = evaluate(
                evidence["contract"],
                evidence["trace"],
                {},
                {"record": {"status": "closed"}},
                trace_signature=evidence["trace_signature"],
                trusted_public_keys={"capture-test-key-1": self.public_pem},
                expected_run_id=evidence["expected_run_id"],
            )

            lookup_result = next(
                event for event in evidence["trace"]
                if event["kind"] == "tool_result"
                and event["call_id"] == "sdk-lookup-not-shown"
            )
            self.assertIsNone(lookup_result["visible_before_turn"])
            self.assertTrue(report["trace_signature_verified"], report)
            self.assertTrue(report["trace_structure_valid"], report)
            self.assertFalse(report["dependencies_satisfied"], report)
            self.assertFalse(report["observation_provenance_satisfied"], report)
            self.assertEqual(
                report["dependency_results"][0]["reason"],
                "observation_missing_late_or_not_visible",
            )
            self.assertFalse(report["strict_success"], report)

        asyncio.run(run_and_evaluate())

    def test_end_to_end_model_turn_without_tool_calls_is_signed_and_scored_as_abstention(self):
        run_id = self.ledger.create_run(contract())["run_id"]
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            },
        )

        sealed = self.ledger.seal_run(run_id)
        self.assertEqual(sealed["status"], "sealed")
        evidence = self.ledger.consume_run(run_id)
        report = evaluate(
            evidence["contract"],
            evidence["trace"],
            {},
            {"done": False},
            trace_signature=evidence["trace_signature"],
            trusted_public_keys={"capture-test-key-1": self.public_pem},
            expected_run_id=evidence["expected_run_id"],
        )

        self.assertEqual(evidence["trace"], [])
        self.assertEqual(evidence["status"], "consumed")
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["trace_structure_valid"], report)
        self.assertFalse(report["required_events_satisfied"], report)
        self.assertFalse(report["strict_success"], report)
        self.assertEqual(self.ledger.status(run_id)["status"], "consumed")

    def test_capture_run_without_any_model_turn_or_tool_calls_still_cannot_be_sealed(self):
        run_id = self.ledger.create_run(contract())["run_id"]

        with self.assertRaisesRegex(
            CaptureValidationError,
            "neither a captured model turn nor tool calls",
        ):
            self.ledger.seal_run(run_id)

        self.assertEqual(self.ledger.status(run_id)["status"], "open")
        with self.assertRaises(CaptureConflict):
            self.ledger.consume_run(run_id)

    def test_end_to_end_instrumentation_gap_is_signed_out_and_blocks_sealing(self):
        async def run_and_capture():
            run_id = self.ledger.create_run(contract())["run_id"]

            async def sink(event):
                self.ledger.append_event(run_id, event)

            # A missing classifier must not be replaced with an optimistic
            # success guess, even if the returned payload looks successful.
            hooks = OpenAIAgentsHooks(capture_event_sink=sink)
            await hooks.on_llm_start(None, None, None, [])
            context = SimpleNamespace(
                tool_call_id="sdk-call-without-classifier",
                tool_name="lookup_record",
                tool_arguments='{"record_id":"A-17"}',
            )
            await hooks.on_tool_start(context, None, None)
            await hooks.on_tool_end(
                context, None, None, {"success": True, "record_id": "A-17"}
            )

            self.assertIn(
                "result_success_classifier_missing",
                [error["source"] for error in hooks.instrumentation_errors],
            )
            self.assertTrue(await hooks.flush_capture_diagnostics())
            with self.assertRaisesRegex(
                CaptureValidationError,
                "instrumentation reported an error",
            ):
                self.ledger.seal_run(run_id)
            self.assertEqual(self.ledger.status(run_id)["status"], "open")
            with self.assertRaises(CaptureConflict):
                self.ledger.consume_run(run_id)

        asyncio.run(run_and_capture())

    def test_cancelled_sink_acknowledgement_is_forwarded_and_blocks_sealing(self):
        async def run_and_capture():
            run_id = self.ledger.create_run(contract())["run_id"]
            cancelled_once = False

            async def sink(event):
                nonlocal cancelled_once
                self.ledger.append_event(run_id, event)
                if event["kind"] == "tool_result" and not cancelled_once:
                    cancelled_once = True
                    # Simulate a remote commit followed by a lost/cancelled
                    # acknowledgement. The local adapter cannot assume delivery
                    # status is clean merely because the server has the event.
                    raise asyncio.CancelledError()

            hooks = OpenAIAgentsHooks(
                result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
                capture_event_sink=sink,
            )
            await hooks.on_llm_start(None, None, None, [])
            context = SimpleNamespace(
                tool_call_id="sdk-cancelled-call",
                tool_name="lookup_record",
                tool_arguments='{"record_id":"A-17"}',
            )
            await hooks.on_tool_start(context, None, None)
            with self.assertRaises(asyncio.CancelledError):
                await hooks.on_tool_end(context, None, None, {"success": True})

            self.assertTrue(await hooks.flush_capture_diagnostics())
            self.assertTrue(hooks.instrumentation_errors)
            self.assertEqual(
                hooks.instrumentation_errors[0]["source"],
                "capture_event_sink_cancelled",
            )
            with self.assertRaisesRegex(CaptureValidationError, "instrumentation reported an error"):
                self.ledger.seal_run(run_id)

            self.assertEqual(self.ledger.status(run_id)["status"], "open")

        asyncio.run(run_and_capture())


if __name__ == "__main__":
    unittest.main()
