"""PostgreSQL-backed action-ledger tests using independent spawned workers."""
from __future__ import annotations

import copy
import importlib.util
import multiprocessing
import os
import unittest
import uuid
from typing import Any

from ghostcap_v06.action_gateway import (
    BackendRefundPolicy,
    IdempotencyConflict,
    verify_backend_action_receipt,
)
from ghostcap_v06.postgres_action_gateway import PostgresRefundBackend

POSTGRES_DSN = os.environ.get("GHOSTCAP_TEST_POSTGRES_DSN")
PSYCOPG_AVAILABLE = importlib.util.find_spec("psycopg") is not None
CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None


def _postgres_refund_worker(
    dsn: str,
    schema: str,
    policy_values: dict[str, Any],
    private_key_pem: bytes,
    request: dict[str, Any],
    barrier: Any,
    result_queue: Any,
) -> None:
    """Construct a separate backend instance/connection in each OS process."""
    try:
        policy = BackendRefundPolicy(
            policy_id=policy_values["policy_id"],
            policy_version=policy_values["policy_version"],
            contract_sha256=policy_values["contract_sha256"],
            allowed_principal_ids=frozenset(policy_values["allowed_principal_ids"]),
            allowed_resource_ids=frozenset(policy_values["allowed_resource_ids"]),
            allowed_action_ids=frozenset(policy_values["allowed_action_ids"]),
            currency=policy_values["currency"],
            max_refund_minor=policy_values["max_refund_minor"],
        )
        backend = PostgresRefundBackend(
            dsn,
            policy=policy,
            issuer_id="resource-ledger",
            key_id="resource-ledger-key-v1",
            private_key_pem=private_key_pem,
            source_system="payments-resource-ledger",
            schema=schema,
            initialize_schema=False,
        )
        barrier.wait(timeout=30)
        result = backend.execute_refund(
            request,
            authenticated_principal_id=request["principal_id"],
        )
        result_queue.put({
            "ok": True,
            "pid": os.getpid(),
            "idempotent_replay": result["idempotent_replay"],
            "receipt": result["receipt"],
        })
    except BaseException as exc:
        result_queue.put({
            "ok": False,
            "pid": os.getpid(),
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
        })


@unittest.skipUnless(
    POSTGRES_DSN and PSYCOPG_AVAILABLE and CRYPTO_AVAILABLE,
    "set GHOSTCAP_TEST_POSTGRES_DSN and install the postgres-action-ledger extra",
)
class PostgresCrossWorkerActionLedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        cls.context = multiprocessing.get_context("spawn")
        cls.private_key = Ed25519PrivateKey.generate()
        cls.private_key_pem = cls.private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        cls.public_key_pem = cls.private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        cls.policy_values = {
            "policy_id": "refund-policy-17",
            "policy_version": "v1",
            "contract_sha256": "a" * 64,
            "allowed_principal_ids": ["principal-17"],
            "allowed_resource_ids": ["resource-17"],
            "allowed_action_ids": ["refund-17"],
            "currency": "usd",
            "max_refund_minor": 500,
        }
        cls.policy = BackendRefundPolicy(
            policy_id=cls.policy_values["policy_id"],
            policy_version=cls.policy_values["policy_version"],
            contract_sha256=cls.policy_values["contract_sha256"],
            allowed_principal_ids=frozenset(cls.policy_values["allowed_principal_ids"]),
            allowed_resource_ids=frozenset(cls.policy_values["allowed_resource_ids"]),
            allowed_action_ids=frozenset(cls.policy_values["allowed_action_ids"]),
            currency=cls.policy_values["currency"],
            max_refund_minor=cls.policy_values["max_refund_minor"],
        )
    def setUp(self):
        self.schema = "ghostcap_test_" + uuid.uuid4().hex[:16]
        self.backend = PostgresRefundBackend(
            POSTGRES_DSN,
            policy=self.policy,
            issuer_id="resource-ledger",
            key_id="resource-ledger-key-v1",
            private_key_pem=self.private_key_pem,
            source_system="payments-resource-ledger",
            schema=self.schema,
        )
        self.resource_id = "resource-17"
        self.backend.seed_resource(
            resource_id=self.resource_id,
            owner_id="principal-17",
            currency="usd",
            refundable_amount_minor=1000,
            version=7,
        )
        self.request = {
            "run_id": "run-postgres-cross-host-17",
            "task_id": "task-postgres-refund-17",
            "action_id": "refund-17",
            "tool_call_id": "tool-call-postgres-17",
            "principal_id": "principal-17",
            "resource_id": self.resource_id,
            "policy_id": "refund-policy-17",
            "policy_version": "v1",
            "contract_sha256": "a" * 64,
            "amount_minor": 250,
            "currency": "usd",
            "expected_resource_version": 7,
            "idempotency_key": "ghostcap-postgres-refund-00017",
        }

    def tearDown(self):
        import psycopg

        with psycopg.connect(POSTGRES_DSN) as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def _run_two_workers(self, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
        barrier = self.context.Barrier(2)
        result_queue = self.context.Queue()
        workers = [
            self.context.Process(
                target=_postgres_refund_worker,
                args=(
                    POSTGRES_DSN,
                    self.schema,
                    self.policy_values,
                    self.private_key_pem,
                    request,
                    barrier,
                    result_queue,
                ),
                name=f"ghostcap-postgres-action-worker-{index}",
            )
            for index, request in enumerate(requests)
        ]
        results = []
        try:
            for worker in workers:
                worker.start()
            for _ in workers:
                results.append(result_queue.get(timeout=60))
        finally:
            for worker in workers:
                worker.join(timeout=20)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
            result_queue.close()
            result_queue.join_thread()
        self.assertTrue(
            all(worker.exitcode == 0 for worker in workers),
            [worker.exitcode for worker in workers],
        )
        return results

    def test_two_workers_share_one_signed_idempotent_commit(self):
        results = self._run_two_workers([self.request, self.request])
        self.assertTrue(all(item.get("ok") is True for item in results), results)
        self.assertEqual(len({item["pid"] for item in results}), 2)
        self.assertEqual(
            sorted(item["idempotent_replay"] for item in results),
            [False, True],
        )
        receipts = [item["receipt"] for item in results]
        self.assertEqual(receipts[0], receipts[1])
        package = receipts[0]

        verification = verify_backend_action_receipt(
            package,
            expected_request=self.request,
            expected_policy=self.policy,
            trusted_issuer_public_keys={
                "resource-ledger": {
                    "resource-ledger-key-v1": self.public_key_pem
                }
            },
            trusted_source_systems={
                "resource-ledger": {"payments-resource-ledger"}
            },
        )
        self.assertTrue(verification["verified"], verification)
        self.assertEqual(verification["outcome"], "succeeded")
        self.assertEqual(
            verification["action_receipt"]["resource_version_before"], 7
        )
        self.assertEqual(
            verification["action_receipt"]["resource_version_after"], 8
        )

        resource = self.backend.get_resource(self.resource_id)
        self.assertEqual(resource["refundable_amount_minor"], 750)
        self.assertEqual(resource["version"], 8)
        stored = self.backend.get_action_receipt(
            package["evidence"]["transaction_id"],
            authenticated_principal_id="principal-17",
        )
        self.assertEqual(stored, package)

        tampered = copy.deepcopy(package)
        tampered["evidence"]["refundable_amount_after_minor"] = 749
        tampered_verification = verify_backend_action_receipt(
            tampered,
            expected_request=self.request,
            expected_policy=self.policy,
            trusted_issuer_public_keys={
                "resource-ledger": {
                    "resource-ledger-key-v1": self.public_key_pem
                }
            },
            trusted_source_systems={
                "resource-ledger": {"payments-resource-ledger"}
            },
        )
        self.assertFalse(tampered_verification["verified"])
        self.assertTrue(
            any("signature" in error.casefold()
                for error in tampered_verification["errors"]),
            tampered_verification,
        )

        changed_request = dict(self.request, amount_minor=251)
        with self.assertRaises(IdempotencyConflict):
            self.backend.execute_refund(
                changed_request,
                authenticated_principal_id="principal-17",
            )
        unchanged = self.backend.get_resource(self.resource_id)
        self.assertEqual(unchanged["refundable_amount_minor"], 750)
        self.assertEqual(unchanged["version"], 8)

    def test_authenticated_http_action_service_uses_postgres_backend(self):
        from fastapi.testclient import TestClient
        from ghostcap_v06.action_gateway_service import create_app

        token = "ghostcap-postgres-http-token-" + ("x" * 32)
        client = TestClient(
            create_app(
                self.backend,
                principal_tokens={token: "principal-17"},
            )
        )
        headers = {
            "Authorization": "Bearer " + token,
            "Idempotency-Key": "ghostcap-postgres-http-000017",
        }

        resource = client.get(
            "/v1/resources/resource-17",
            headers={"Authorization": headers["Authorization"]},
        )
        self.assertEqual(resource.status_code, 200, resource.text)
        self.assertEqual(resource.json()["version"], 7)

        body = {
            "run_id": self.request["run_id"],
            "task_id": self.request["task_id"],
            "action_id": self.request["action_id"],
            "tool_call_id": self.request["tool_call_id"],
            "policy_id": self.request["policy_id"],
            "policy_version": self.request["policy_version"],
            "contract_sha256": self.request["contract_sha256"],
            "amount_minor": self.request["amount_minor"],
            "currency": self.request["currency"],
            "expected_resource_version": self.request["expected_resource_version"],
        }
        created = client.post(
            "/v1/resources/resource-17/refunds",
            headers=headers,
            json=body,
        )
        self.assertEqual(created.status_code, 201, created.text)
        receipt = created.json()["receipt"]
        transaction_id = receipt["evidence"]["transaction_id"]

        replay = client.post(
            "/v1/resources/resource-17/refunds",
            headers=headers,
            json=body,
        )
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["idempotent_replay"])
        self.assertEqual(replay.json()["receipt"], receipt)

        readback = client.get(
            f"/v1/actions/{transaction_id}/receipt",
            headers={"Authorization": headers["Authorization"]},
        )
        self.assertEqual(readback.status_code, 200, readback.text)
        self.assertEqual(readback.json(), receipt)
        self.assertEqual(
            self.backend.get_resource("resource-17")["refundable_amount_minor"],
            750,
        )

    def test_competing_distinct_workers_obey_resource_row_version_lock(self):
        first = dict(
            self.request,
            tool_call_id="tool-call-postgres-first",
            idempotency_key="ghostcap-postgres-first-000001",
        )
        second = dict(
            self.request,
            tool_call_id="tool-call-postgres-second",
            idempotency_key="ghostcap-postgres-second-00001",
        )
        results = self._run_two_workers([first, second])
        successes = [item for item in results if item.get("ok") is True]
        failures = [item for item in results if item.get("ok") is False]
        self.assertEqual(len(successes), 1, results)
        self.assertEqual(len(failures), 1, results)
        self.assertEqual(failures[0]["error_type"], "StaleResourceVersion")
        resource = self.backend.get_resource(self.resource_id)
        self.assertEqual(resource["refundable_amount_minor"], 750)
        self.assertEqual(resource["version"], 8)


if __name__ == "__main__":
    unittest.main()
