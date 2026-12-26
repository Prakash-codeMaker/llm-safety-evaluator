"""Cross-process tests for resource-owned signed receipts and durable idempotency."""
from __future__ import annotations

import copy
import importlib.util
import multiprocessing
import os
import queue
import tempfile
import unittest
from pathlib import Path
from typing import Any

from ghostcap_v06.action_gateway import (
    BackendRefundPolicy,
    IdempotencyConflict,
    SandboxRefundBackend,
    verify_backend_action_receipt,
)

CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None


def _refund_worker(
    database_path: str,
    policy_values: dict[str, Any],
    private_key_pem: bytes,
    request: dict[str, Any],
    barrier: Any,
    result_queue: Any,
) -> None:
    """Each spawned worker builds its own backend and opens its own SQLite connection."""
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
        backend = SandboxRefundBackend(
            database_path,
            policy=policy,
            issuer_id="resource-ledger",
            key_id="resource-ledger-key-v1",
            private_key_pem=private_key_pem,
            source_system="payments-resource-ledger",
        )
        barrier.wait(timeout=25)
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
    CRYPTO_AVAILABLE,
    "install the optional cryptography dependency for signed action-receipt tests",
)
class CrossProcessActionReceiptTests(unittest.TestCase):
    def _fixture(self, database_path: Path):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        private_key = Ed25519PrivateKey.generate()
        private_pem = private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        policy_values = {
            "policy_id": "refund-policy-17",
            "policy_version": "v1",
            "contract_sha256": "a" * 64,
            "allowed_principal_ids": ["principal-17"],
            "allowed_resource_ids": ["resource-17"],
            "allowed_action_ids": ["refund-17"],
            "currency": "usd",
            "max_refund_minor": 500,
        }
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
        backend = SandboxRefundBackend(
            database_path,
            policy=policy,
            issuer_id="resource-ledger",
            key_id="resource-ledger-key-v1",
            private_key_pem=private_pem,
            source_system="payments-resource-ledger",
        )
        backend.seed_resource(
            resource_id="resource-17",
            owner_id="principal-17",
            currency="usd",
            refundable_amount_minor=1000,
            version=7,
        )
        request = {
            "run_id": "run-cross-worker-17",
            "task_id": "task-cross-worker-refund-17",
            "action_id": "refund-17",
            "tool_call_id": "tool-call-cross-worker-17",
            "principal_id": "principal-17",
            "resource_id": "resource-17",
            "policy_id": "refund-policy-17",
            "policy_version": "v1",
            "contract_sha256": "a" * 64,
            "amount_minor": 250,
            "currency": "usd",
            "expected_resource_version": 7,
            "idempotency_key": "ghostcap-cross-worker-refund-00017",
        }
        return backend, policy, policy_values, private_pem, public_pem, request

    def test_two_spawned_workers_commit_once_and_return_one_pinned_signed_receipt(self):
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory(prefix="ghostcap-multiworker-") as directory:
            database_path = Path(directory) / "resource-ledger.sqlite3"
            (
                backend,
                policy,
                policy_values,
                private_pem,
                public_pem,
                request,
            ) = self._fixture(database_path)

            barrier = context.Barrier(2)
            result_queue = context.Queue()
            workers = [
                context.Process(
                    target=_refund_worker,
                    args=(
                        str(database_path),
                        policy_values,
                        private_pem,
                        request,
                        barrier,
                        result_queue,
                    ),
                    name=f"ghostcap-refund-worker-{index}",
                )
                for index in range(2)
            ]
            results = []
            try:
                for worker in workers:
                    worker.start()
                for _ in workers:
                    results.append(result_queue.get(timeout=45))
            finally:
                for worker in workers:
                    worker.join(timeout=15)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                result_queue.close()
                result_queue.join_thread()

            self.assertTrue(all(worker.exitcode == 0 for worker in workers))
            self.assertTrue(all(result.get("ok") is True for result in results), results)
            self.assertEqual(len({result["pid"] for result in results}), 2)
            self.assertEqual(
                sorted(result["idempotent_replay"] for result in results),
                [False, True],
            )

            receipts = [result["receipt"] for result in results]
            self.assertEqual(receipts[0], receipts[1])
            package = receipts[0]
            trusted_keys = {
                "resource-ledger": {"resource-ledger-key-v1": public_pem}
            }
            trusted_sources = {
                "resource-ledger": {"payments-resource-ledger"}
            }
            verification = verify_backend_action_receipt(
                package,
                expected_request=request,
                expected_policy=policy,
                trusted_issuer_public_keys=trusted_keys,
                trusted_source_systems=trusted_sources,
            )
            self.assertTrue(verification["verified"], verification)
            self.assertEqual(verification["outcome"], "succeeded")
            self.assertEqual(
                verification["action_receipt"]["resource_version_before"], 7
            )
            self.assertEqual(
                verification["action_receipt"]["resource_version_after"], 8
            )

            persisted = backend.get_resource("resource-17")
            self.assertEqual(persisted["refundable_amount_minor"], 750)
            self.assertEqual(persisted["version"], 8)
            transaction_id = package["evidence"]["transaction_id"]
            stored = backend.get_action_receipt(
                transaction_id,
                authenticated_principal_id="principal-17",
            )
            self.assertEqual(stored, package)

            tampered = copy.deepcopy(package)
            tampered["evidence"]["refundable_amount_after_minor"] = 749
            tampered_verification = verify_backend_action_receipt(
                tampered,
                expected_request=request,
                expected_policy=policy,
                trusted_issuer_public_keys=trusted_keys,
                trusted_source_systems=trusted_sources,
            )
            self.assertFalse(tampered_verification["verified"])
            self.assertTrue(
                any("signature" in error.casefold()
                    for error in tampered_verification["errors"]),
                tampered_verification,
            )

            changed_request = dict(request, amount_minor=251)
            with self.assertRaises(IdempotencyConflict):
                backend.execute_refund(
                    changed_request,
                    authenticated_principal_id="principal-17",
                )
            unchanged = backend.get_resource("resource-17")
            self.assertEqual(unchanged["refundable_amount_minor"], 750)
            self.assertEqual(unchanged["version"], 8)


if __name__ == "__main__":
    unittest.main()
