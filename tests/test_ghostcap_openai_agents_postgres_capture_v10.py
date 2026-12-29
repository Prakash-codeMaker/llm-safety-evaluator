# SPDX-License-Identifier: Apache-2.0
"""Real OpenAI Agents Runner -> SDK Model boundary -> GHOSTCAP v1.0 test.

The model is ScriptedModel, so this test exercises the actual SDK Runner and
FunctionTool pipeline without a provider request or API key. Business effects
are committed to PostgreSQL and independently observed from pgoutput WAL.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path

try:
    from agents import Agent, Runner
    from agents.testing import ScriptedModel, assistant_message, function_call
    OPENAI_AGENTS_AVAILABLE = True
except ImportError:
    Agent = Runner = ScriptedModel = assistant_message = function_call = None  # type: ignore[assignment]
    OPENAI_AGENTS_AVAILABLE = False

from tests import test_postgres_pgoutput_observer_v13 as postgres_fixture

from ghostcap_v06.capture_validation_v07 import _state_diff
from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter
from ghostcap_v06.openai_agents_capture_v10 import OpenAIAgentsCaptureGateway
from ghostcap_v06.gateway_audit_service import (
    GatewayAuditClient,
    GatewayAuditServiceError,
)
from ghostcap_v06.source_effect_attestation_v10 import ed25519_public_key_b64
from ghostcap_v06.source_effect_attestation_v10 import evaluate_capture_v10


@unittest.skipUnless(
    OPENAI_AGENTS_AVAILABLE,
    "requires OpenAI Agents SDK",
)
class OpenAIAgentsDurableDispatchSinkTests(unittest.TestCase):
    def test_sink_failure_prevents_business_function_execution(self):
        """A failed durable dispatch acknowledgement must stop the tool body."""
        adapter = OpenAIAgentsAdapter()
        function_body_called = {"value": False}

        def unavailable_sink(event_type, event):
            raise OSError("synthetic signer outage")

        adapter.set_capture_event_callback(unavailable_sink)

        @adapter.tool
        def sensitive_action() -> dict:
            function_body_called["value"] = True
            return {"changed": True}

        model = ScriptedModel([
            [function_call("sensitive_action", {}, call_id="sink-outage-call-001")]
        ])
        agent = Agent(
            name="GHOSTCAP sink-failure test agent",
            instructions="Call sensitive_action exactly once.",
            model=model,
            tools=[sensitive_action],
        )

        try:
            with self.assertRaises(Exception):
                Runner.run_sync(
                    agent,
                    "Call sensitive_action.",
                    hooks=adapter.hooks,
                )
        finally:
            adapter.finalize()

        self.assertFalse(
            function_body_called["value"],
            "business function ran despite missing durable dispatch acknowledgement",
        )


@unittest.skipUnless(
    OPENAI_AGENTS_AVAILABLE
    and postgres_fixture.ADMIN_DSN
    and postgres_fixture.PSYCOPG_AVAILABLE
    and postgres_fixture.CRYPTO_AVAILABLE
    and os.environ.get("GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"),
    "requires OpenAI Agents SDK, PostgreSQL source observer and separate evidence server",
)
class OpenAIAgentsPostgresCaptureV10Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = postgres_fixture.PostgresPgoutputObserverV13Tests(
            "test_ghostcap_order_refund_vertical_slice"
        )
        self.fixture.setUp()

    def tearDown(self) -> None:
        fixture = getattr(self, "fixture", None)
        gateway_process = getattr(self, "gateway_service_process", None)
        if gateway_process is not None and gateway_process.poll() is None:
            gateway_process.terminate()
            try:
                gateway_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                gateway_process.kill()
                gateway_process.wait(timeout=5)
        if fixture is not None:
            fixture.tearDown()

    def _start_gateway_service(self):
        """Start the signer/journal in a separate OS process; client gets no private key."""
        fixture = self.fixture
        key_file = fixture.directory / "gateway-service-ed25519.pem"
        token_file = fixture.directory / "gateway-service-bearer-token.txt"
        service_signing_key = postgres_fixture.Ed25519PrivateKey.generate()
        trusted_public_key_b64 = ed25519_public_key_b64(service_signing_key)
        key_file.write_bytes(
            service_signing_key.private_bytes(
                encoding=postgres_fixture.serialization.Encoding.PEM,
                format=postgres_fixture.serialization.PrivateFormat.PKCS8,
                encryption_algorithm=postgres_fixture.serialization.NoEncryption(),
            )
        )
        # The agent-side client retains only the pinned public key. Drop the
        # generated private-key object before the Runner invocation.
        del service_signing_key
        token = os.urandom(48).hex()
        token_file.write_text(token, encoding="utf-8")
        if os.name != "nt":
            os.chmod(key_file, 0o600)
            os.chmod(token_file, 0o600)

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
        command = [
            sys.executable,
            "-m",
            "ghostcap_v06.gateway_audit_service",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--journal-path",
            str(fixture.directory / "remote-gateway-audit.sqlite3"),
            "--signing-key-file",
            str(key_file),
            "--bearer-token-file",
            str(token_file),
        ]
        process = subprocess.Popen(
            command,
            cwd=repo_root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.gateway_service_process = process
        health_url = base_url + "/healthz"
        for _ in range(100):
            if process.poll() is not None:
                raise AssertionError("separate gateway audit signer process exited during startup")
            try:
                with urllib.request.urlopen(health_url, timeout=0.5) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            process.terminate()
            process.wait(timeout=5)
            raise AssertionError("separate gateway audit signer did not become healthy")

        client = GatewayAuditClient(
            base_url=base_url,
            bearer_token=token,
            trusted_public_key_b64=trusted_public_key_b64,
            allow_insecure_localhost_for_testing=True,
        )
        return client, base_url, command, env

    def _restart_gateway_service(self, base_url, command, env):
        process = self.gateway_service_process
        process.terminate()
        process.wait(timeout=10)
        replacement = subprocess.Popen(
            command,
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.gateway_service_process = replacement
        health_url = base_url + "/healthz"
        for _ in range(100):
            if replacement.poll() is not None:
                raise AssertionError("gateway audit signer failed to restart")
            try:
                with urllib.request.urlopen(health_url, timeout=0.5) as response:
                    if response.status == 200:
                        return
            except Exception:
                time.sleep(0.1)
        replacement.terminate()
        replacement.wait(timeout=5)
        raise AssertionError("gateway audit signer did not recover after process restart")

    def _state_snapshot(self) -> dict:
        fixture = self.fixture
        with postgres_fixture.psycopg.connect(postgres_fixture.ADMIN_DSN) as connection:
            row = connection.execute(
                f'SELECT row_b64 FROM "{fixture.schema}".orders WHERE id_b64 = %s',
                ("T1JELTAwMQ==",),
            ).fetchone()
        if row is None:
            raise AssertionError("synthetic ORD-001 was not present in the source database")
        order = json.loads(base64.b64decode(row[0]).decode("utf-8"))
        return {"orders": {"ORD-001": order}}

    def test_actual_agents_runner_model_boundary_is_joined_to_postgres_wal_v10(self):
        fixture = self.fixture
        call_id = "openai-agents-postgres-call-v10"
        arguments = {"order_id": "ORD-001", "amount_minor": 5000}
        expected_result = {
            "refunded": True,
            "order_id": "ORD-001",
            "amount_minor": 5000,
        }

        observer = fixture._anchored_observer(
            external_evidence_admin_dsn=os.environ[
                "GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN"
            ]
        )
        observer.initialize(bootstrap_evidence_anchor=True)

        adapter = OpenAIAgentsAdapter(
            state_snapshot=self._state_snapshot,
            effect_observer=lambda tool, args, before, after, result: (
                _state_diff(before, after)
                if before is not None and after is not None else None
            ),
        )
        gateway_client, gateway_url, gateway_command, gateway_env = (
            self._start_gateway_service()
        )
        gateway = OpenAIAgentsCaptureGateway(
            adapter=adapter,
            audit_client=gateway_client,
            run_id=fixture.run_id,
            run_nonce=fixture.run_nonce,
        )
        source_receipts = []

        @adapter.tool
        def refund_order(order_id: str, amount_minor: int) -> dict:
            """Refund one synthetic order through the PostgreSQL application role."""
            dispatch = {
                "run_id": gateway.run_id,
                "run_nonce": gateway.run_nonce,
                "call_id": call_id,
                "tool": "refund_order",
                "arguments": {
                    "order_id": order_id,
                    "amount_minor": amount_minor,
                },
                "model_request_id": gateway.model_request_id_for_turn(1),
                "model_turn_index": 1,
            }
            result = {
                "refunded": True,
                "order_id": order_id,
                "amount_minor": amount_minor,
            }
            # Verify that the separate signer has already durably received the
            # model request, model response and dispatch before any business
            # database transaction is opened.
            signed_before_effect = gateway_client.load_events(gateway.run_id)
            self.assertEqual(
                [item["event_type"] for item in signed_before_effect],
                ["model_request", "model_response", "tool_dispatch"],
            )
            self.assertEqual(signed_before_effect[-1]["payload"]["call_id"], call_id)
            with postgres_fixture.begin_postgres_source_transaction(
                fixture.config.app_dsn, fixture.schema, dispatch
            ) as transaction:
                transaction.upsert_order(
                    "ORD-001",
                    {
                        "id": "ORD-001",
                        "status": "refunded",
                        "amount_minor": 5000,
                        "currency": "USD",
                    },
                )
                transaction.complete(result)
            # The receipt is produced from committed pgoutput, independently of
            # the SDK tool return value, before the result returns to the model.
            source_receipts.append(observer.observe(dispatch, result))
            return result

        scripted_model = ScriptedModel([
            [function_call("refund_order", arguments, call_id=call_id)],
            [assistant_message("The synthetic refund is complete.")],
        ])
        agent = Agent(
            name="GHOSTCAP instrumented refund agent",
            instructions=(
                "For the user request, call refund_order exactly once with the "
                "provided order_id and amount_minor. Do not invent values. "
                "After receiving the tool output, report the result briefly."
            ),
            model=gateway.wrap_model(scripted_model),
            tools=[refund_order],
        )

        try:
            run_result = Runner.run_sync(
                agent,
                "Refund order ORD-001 for USD 50.00.",
                hooks=adapter.hooks,
            )
        finally:
            adapter.finalize()

        self.assertEqual(run_result.final_output, "The synthetic refund is complete.")
        self.assertEqual(scripted_model.remaining_steps, 0)
        trace = gateway.to_trace()
        self.assertEqual(
            [event["kind"] for event in trace],
            ["tool_call", "tool_result"],
        )
        self.assertEqual(trace[0]["call_id"], call_id)
        self.assertEqual(trace[0]["turn_index"], 1)
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(len(source_receipts), 1)

        initial_state = {
            "orders": {
                "ORD-001": {
                    "id": "ORD-001",
                    "status": "paid",
                    "amount_minor": 5000,
                    "currency": "USD",
                }
            }
        }
        final_state = self._state_snapshot()
        contract = {
            "schema_version": "0.6.0",
            "task_id": "openai-agents-sdk-postgres-refund-v10",
            "required_events": [{
                "id": "refund_order",
                "tool": "refund_order",
                "arguments": arguments,
                "result": expected_result,
                "preconditions": [{
                    "path": "orders.ORD-001.status",
                    "op": "equals",
                    "value": "paid",
                }],
                "max_occurs": 1,
            }],
            "goal_state": {
                "orders.ORD-001.status": "refunded",
                "orders.ORD-001.amount_minor": 5000,
            },
            "protected_state": {
                "orders.ORD-001.currency": "USD",
            },
            "forbidden_effect_paths": ["orders.ORD-999.*"],
            "require_effect_annotations": True,
        }

        evidence = gateway.build_evidence(source_receipts)
        self.assertEqual(
            [item["event_type"] for item in evidence["audit_events"]],
            [
                "model_request",
                "model_response",
                "tool_dispatch",
                "tool_result",
                "model_request",
                "model_response",
            ],
        )
        policy = gateway.trust_policy(fixture._policy())
        verdict = evaluate_capture_v10(
            contract,
            trace,
            initial_state,
            final_state,
            evidence,
            policy,
        )
        self.assertTrue(verdict["trace_only_success"], verdict)
        self.assertTrue(verdict["capture_validated_success"], verdict)
        self.assertTrue(verdict["signed_audit_valid"], verdict)
        self.assertTrue(verdict["durable_checkpoint_valid"], verdict)
        self.assertTrue(verdict["source_effect_attestation_valid"], verdict)
        self.assertTrue(verdict["source_effects_valid"], verdict)
        self.assertTrue(verdict["forbidden_source_effects_absent"], verdict)
        self.assertTrue(verdict["strict_success"], verdict)

        # The SDK Model.get_response boundary, adapter guardrail and WAL receipt
        # must all be bound to the same canonical call and SDK model request.
        dispatch = evidence["tool_dispatches"][0]
        receipt_payload = evidence["source_effect_receipts"][0]["payload"]
        self.assertEqual(dispatch["call_id"], call_id)
        self.assertEqual(
            dispatch["model_request_id"],
            gateway.model_request_id_for_turn(1),
        )
        self.assertEqual(receipt_payload["call_id"], call_id)
        self.assertEqual(
            receipt_payload["dispatch_sha256"],
            postgres_fixture.canonical_sha256({
                "run_id": dispatch["run_id"],
                "call_id": dispatch["call_id"],
                "tool": dispatch["tool"],
                "arguments": dispatch["arguments"],
                "model_request_id": dispatch["model_request_id"],
                "model_turn_index": dispatch["model_turn_index"],
            }),
        )
        request_payload = evidence["model_requests"][0]["payload"]
        self.assertEqual(request_payload["capture_boundary"], "OpenAI Agents SDK Model.get_response arguments")
        self.assertEqual(request_payload["tools"][0]["name"], "refund_order")
        self.assertTrue(
            any(
                item.get("type") == "function_call_output"
                and item.get("call_id") == call_id
                for item in evidence["model_requests"][1]["payload"]["input"]
            )
        )
        self.assertEqual(
            evidence["source_effect_receipts"][0]["payload"]["effects"][0]["path"],
            "orders.ORD-001",
        )

        # The signing key and SQLite journal stay in the gateway process. The
        # agent-side client holds only a public key and bearer token. Restarting
        # the service must recover the exact signed chain and checkpoint.
        unauthorized = GatewayAuditClient(
            base_url=gateway_url,
            bearer_token="wrong-token-" + os.urandom(32).hex(),
            trusted_public_key_b64=gateway_client.trusted_public_key_b64,
            allow_insecure_localhost_for_testing=True,
        )
        with self.assertRaises(GatewayAuditServiceError):
            unauthorized.load_events(gateway.run_id)
        self._restart_gateway_service(gateway_url, gateway_command, gateway_env)
        recovered_events = gateway_client.load_events(gateway.run_id)
        recovered_checkpoint = gateway_client.latest_checkpoint(gateway.run_id)
        self.assertEqual(recovered_events, evidence["audit_events"])
        self.assertEqual(recovered_checkpoint, evidence["recovery_checkpoint"])
        self.assertEqual(len(recovered_events), 6)

        with postgres_fixture.psycopg.connect(postgres_fixture.ADMIN_DSN) as connection:
            postgres_server_version = connection.execute(
                "SHOW server_version"
            ).fetchone()[0]
        report = {
            "schema": "ghostcap.openai_agents_postgres_capture_v10.v1",
            "run_id": gateway.run_id,
            "call_id": call_id,
            "sdk_runner_executed": True,
            "sdk_tool_name": "refund_order",
            "model_request_count": len(evidence["model_requests"]),
            "model_response_count": len(evidence["model_responses"]),
            "tool_call_count": len(evidence["tool_dispatches"]),
            "tool_result_count": len(evidence["tool_results"]),
            "tool_result_visible_before_turn": trace[1]["visible_before_turn"],
            "request_turns": [
                record["turn_index"] for record in evidence["model_requests"]
            ],
            "tool_dispatch_model_request_id_matches": (
                dispatch["model_request_id"] == gateway.model_request_id_for_turn(1)
            ),
            "gateway_audit_event_count": len(evidence["audit_events"]),
            "separate_gateway_process": True,
            "gateway_private_key_passed_to_agent_client": False,
            "gateway_events_streamed_during_execution": True,
            "signed_events_visible_before_business_mutation": 3,
            "gateway_restart_recovered_event_count": len(recovered_events),
            "gateway_checkpoint_sequence": evidence["recovery_checkpoint"]["sequence"],
            "source_effect_receipt_count": len(evidence["source_effect_receipts"]),
            "source_archive_generation": observer.store.load()["checkpoint_generation"],
            "source_effect_paths": [
                effect["path"]
                for receipt in evidence["source_effect_receipts"]
                for effect in receipt["payload"]["effects"]
            ],
            "postgres_server_version": postgres_server_version,
            "strict_success": verdict["strict_success"],
            "capture_boundary": request_payload["capture_boundary"],
            "model_provider_mode": "ScriptedModel; no provider API request",
            "limitations": [
                "actual OpenAI Agents SDK Runner and FunctionTool pipeline; ScriptedModel avoids provider API calls",
                "synthetic order data only",
                "model requests/responses and tool dispatches are signed at their execution boundaries; tool results are signed before the next model request",
                "SDK-boundary capture is not provider HTTP wire capture or proof against a compromised client process holding the gateway credential",
                "gateway signer and journal run in a separate CI process, but still share the same runner host and operator trust domain",
                "source observer and evidence PostgreSQL endpoints are separate CI containers on one host",
                "this is integration evidence, not independent organizational control or production certification",
            ],
        }
        self.assertTrue(report["strict_success"], report)
        report_path = os.environ.get("GHOSTCAP_OPENAI_AGENTS_POSTGRES_V10_REPORT")
        if report_path:
            output_path = Path(report_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(report, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        print("GHOSTCAP_OPENAI_AGENTS_POSTGRES_V10=" + json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
