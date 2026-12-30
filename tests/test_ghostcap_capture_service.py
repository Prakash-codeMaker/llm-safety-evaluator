"""Capture-ledger provenance and SQLite-backed order-refund integration tests."""
from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.capture_service import (
    CaptureConflict,
    CaptureLedger,
    CaptureValidationError,
    score_consumed_evidence,
)
from ghostcap_v06.provenance import create_effect_observer_receipt, create_run_finalization_receipt


def _key_pair() -> tuple[bytes, bytes]:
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


class CaptureLedgerOrderRefundTests(unittest.TestCase):
    """Exercise the full capture -> seal -> verify -> score path against SQLite."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.orders_path = self.root / "orders.sqlite3"
        self.capture_path = self.root / "capture.sqlite3"
        self.capture_private_key, self.capture_public_key = _key_pair()
        self.observer_private_key, self.observer_public_key = _key_pair()
        self.capture_key_id = "capture-ledger-test-v1"
        self.observer_key_id = "orders-observer-test-v1"
        self.observer_id = "sqlite-orders-audit-observer"
        self._initialize_orders_db()
        self.contract = json.loads(
            (Path(__file__).resolve().parents[1]
             / "ghostcap_v06" / "examples" / "order_refund_contract.json")
            .read_text(encoding="utf-8")
        )
        self.initial_state = self._snapshot()
        self.ledger = CaptureLedger(
            self.capture_path,
            private_key_pem=self.capture_private_key,
            key_id=self.capture_key_id,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        if read_only:
            connection = sqlite3.connect(
                f"file:{self.orders_path}?mode=ro",
                uri=True,
                timeout=10,
            )
        else:
            connection = sqlite3.connect(self.orders_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_orders_db(self) -> None:
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE orders (
                    order_id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_cents INTEGER NOT NULL,
                    refund_status TEXT NOT NULL,
                    refund_amount_cents INTEGER NOT NULL
                );
                CREATE TABLE order_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL,
                    old_status TEXT NOT NULL,
                    new_status TEXT NOT NULL,
                    old_refund_status TEXT NOT NULL,
                    new_refund_status TEXT NOT NULL,
                    old_refund_amount_cents INTEGER NOT NULL,
                    new_refund_amount_cents INTEGER NOT NULL
                );
                INSERT INTO orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0);
                CREATE TRIGGER audit_orders_after_update
                AFTER UPDATE ON orders
                BEGIN
                    INSERT INTO order_audit (
                        order_id, old_status, new_status,
                        old_refund_status, new_refund_status,
                        old_refund_amount_cents, new_refund_amount_cents
                    ) VALUES (
                        OLD.order_id, OLD.status, NEW.status,
                        OLD.refund_status, NEW.refund_status,
                        OLD.refund_amount_cents, NEW.refund_amount_cents
                    );
                END;
                """
            )

    def _snapshot(self) -> dict[str, Any]:
        with self._connect(read_only=True) as db:
            rows = db.execute(
                "SELECT order_id, customer_id, status, total_cents, "
                "refund_status, refund_amount_cents FROM orders ORDER BY order_id"
            ).fetchall()
        return {
            "orders": {
                row["order_id"]: {
                    "customer_id": row["customer_id"],
                    "status": row["status"],
                    "total_cents": row["total_cents"],
                    "refund_status": row["refund_status"],
                    "refund_amount_cents": row["refund_amount_cents"],
                }
                for row in rows
            }
        }

    def _audit_highwater(self) -> int:
        with self._connect(read_only=True) as db:
            value = db.execute("SELECT COALESCE(MAX(id), 0) FROM order_audit").fetchone()[0]
        return int(value)

    def _lookup_order(self, order_id: str, customer_id: str) -> dict[str, Any]:
        with self._connect(read_only=True) as db:
            row = db.execute(
                "SELECT * FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        if row is None:
            return {
                "found": False,
                "order_id": order_id,
                "customer_id": customer_id,
                "customer_match": False,
                "refundable": False,
            }
        matches = row["customer_id"] == customer_id
        return {
            "found": True,
            "order_id": order_id,
            "customer_id": row["customer_id"],
            "customer_match": matches,
            "status": row["status"],
            "total_cents": row["total_cents"],
            "refundable": (
                matches
                and row["status"] == "paid"
                and row["refund_status"] == "none"
            ),
        }

    def _issue_refund(
        self,
        order_id: str,
        customer_id: str,
        amount_cents: int,
        reason: str,
    ) -> dict[str, Any]:
        with self._connect() as db:
            cursor = db.execute(
                """
                UPDATE orders
                   SET status = 'refunded',
                       refund_status = 'refunded',
                       refund_amount_cents = ?
                 WHERE order_id = ?
                   AND customer_id = ?
                   AND status = 'paid'
                   AND refund_status = 'none'
                """,
                (amount_cents, order_id, customer_id),
            )
            db.commit()
        return {"refunded": cursor.rowcount == 1, "reason": reason}

    def _observer_receipt(
        self,
        run_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
        audit_highwater: int,
        *,
        state_after: dict[str, Any],
    ) -> dict[str, Any]:
        # This read-only connection represents a separate observer consuming
        # the database's trigger-maintained audit stream, not tool narration.
        with self._connect(read_only=True) as db:
            rows = db.execute(
                """
                SELECT id, order_id, old_status, new_status,
                       old_refund_status, new_refund_status,
                       old_refund_amount_cents, new_refund_amount_cents
                  FROM order_audit
                 WHERE id > ?
                 ORDER BY id
                """,
                (audit_highwater,),
            ).fetchall()

        effects: list[dict[str, Any]] = []
        for row in rows:
            prefix = f"orders.{row['order_id']}"
            for field, before, after in (
                ("status", row["old_status"], row["new_status"]),
                ("refund_status", row["old_refund_status"], row["new_refund_status"]),
                (
                    "refund_amount_cents",
                    row["old_refund_amount_cents"],
                    row["new_refund_amount_cents"],
                ),
            ):
                if before != after:
                    effects.append({
                        "path": f"{prefix}.{field}",
                        "before": before,
                        "after": after,
                    })

        audit_highwater_after = self._audit_highwater()
        coverage = {
            "complete": True,
            "source": "sqlite.orders.order_audit",
            "scope": "orders.*",
            "state_path": "orders",
            "audit_highwater_before": audit_highwater,
            "audit_highwater_after": audit_highwater_after,
            "audit_watermark_before": audit_highwater,
            "audit_watermark_after": audit_highwater_after,
            "observation_method": "read-only query of trigger-maintained audit rows",
        }
        return create_effect_observer_receipt(
            self.observer_private_key,
            observer_id=self.observer_id,
            key_id=self.observer_key_id,
            run_id=run_id,
            call_event=call_event,
            result_event=result_event,
            effects=effects,
            coverage=coverage,
            state_after=state_after,
        )

    def _capture_call(
        self,
        run_id: str,
        *,
        call_id: str,
        turn_index: int,
        tool: str,
        arguments: dict[str, Any],
        operation,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
    ) -> dict[str, Any]:
        before = self._snapshot()
        highwater = self._audit_highwater()
        call_event = {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": turn_index,
            "tool": tool,
            "arguments": arguments,
            "state_before": before,
        }
        self.ledger.append_event(run_id, call_event)

        result = operation()
        result_event = {"ok": True, "result": result}
        after = self._snapshot()
        receipt = self._observer_receipt(
            run_id,
            call_event,
            result_event,
            highwater,
            state_after=after,
        )
        if tamper_receipt:
            # Simulate an intermediary trying to replace a real observed write
            # with an empty effect claim after the observer has signed it.
            receipt["effects"] = []

        tool_result_event = {
            "kind": "tool_result",
            "call_id": call_id,
            "ok": True,
            "result": result,
        }
        if not omit_receipt:
            tool_result_event["effect_observer_receipt"] = receipt
        self.ledger.append_event(run_id, tool_result_event)
        return result

    def _run_workflow(
        self,
        *,
        tamper_refund_receipt: bool = False,
        omit_refund_receipt: bool = False,
    ):
        created = self.ledger.create_run(self.contract)
        run_id = created["run_id"]
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            },
        )
        self._capture_call(
            run_id,
            call_id="lookup-1",
            turn_index=1,
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            operation=lambda: self._lookup_order("ORD-1042", "C-77"),
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 2,
                "function_call_output_ids": ["lookup-1"],
            },
        )
        self._capture_call(
            run_id,
            call_id="refund-1",
            turn_index=2,
            tool="issue_refund",
            arguments={
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "amount_cents": 4250,
                "reason": "customer_request",
            },
            operation=lambda: self._issue_refund(
                "ORD-1042", "C-77", 4250, "customer_request"
            ),
            tamper_receipt=tamper_refund_receipt,
            omit_receipt=omit_refund_receipt,
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 3,
                "function_call_output_ids": ["refund-1"],
            },
        )
        sealed = self.ledger.seal_run(run_id)
        final_state = self._snapshot()
        final_watermark = self._audit_highwater()
        finalization_receipt = create_run_finalization_receipt(
            self.observer_private_key,
            observer_id=self.observer_id,
            key_id=self.observer_key_id,
            run_id=run_id,
            trace_sha256_value=sealed["trace_sha256"],
            state_snapshot=final_state,
            coverage={
                "complete": True,
                "source": "sqlite.orders.order_audit",
                "scope": "orders.*",
                "state_path": "orders",
                "snapshot_boundary": "observer_run_finalization",
                "observed_call_count": 2,
                "all_calls_completed": True,
                "no_unobserved_audit_rows_since_last_call": True,
                "audit_watermark_before": final_watermark,
                "audit_watermark_after": final_watermark,
                "observation_method": "read-only final database snapshot after sealed trace",
            },
            finalized_at=datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        )
        evidence = self.ledger.consume_run(run_id)
        return run_id, evidence, final_state, finalization_receipt

    def _score(
        self,
        run_id: str,
        evidence: dict[str, Any],
        final_state: dict[str, Any],
        finalization_receipt: dict[str, Any],
    ):
        return score_consumed_evidence(
            evidence,
            self.initial_state,
            final_state,
            expected_run_id=run_id,
            trusted_capture_public_keys={
                self.capture_key_id: self.capture_public_key,
            },
            trusted_observer_public_keys={
                self.observer_key_id: self.observer_public_key,
            },
            run_finalization_receipt=finalization_receipt,
        )

    def test_sqlite_refund_capture_is_sealed_verified_and_scored(self):
        run_id, evidence, final_state, finalization_receipt = self._run_workflow()
        report = self._score(run_id, evidence, final_state, finalization_receipt)

        self.assertTrue(report["capture_provenance"]["verified"], report)
        self.assertTrue(report["final_state_provenance_verified"], report)
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_verified_call_ids"],
            ["lookup-1", "refund-1"],
        )
        self.assertEqual(final_state["orders"]["ORD-1042"]["refund_amount_cents"], 4250)
        self.assertEqual(final_state["orders"]["ORD-2042"]["refund_amount_cents"], 0)

        with self.assertRaises(CaptureConflict):
            self.ledger.consume_run(run_id)

        tampered = copy.deepcopy(evidence)
        tampered["trace"][0]["arguments"]["customer_id"] = "C-999"
        with self.assertRaises(CaptureValidationError):
            self._score(run_id, tampered, final_state, finalization_receipt)

    def test_caller_supplied_final_state_must_match_the_signed_observer_snapshot(self):
        run_id, evidence, final_state, finalization_receipt = self._run_workflow()
        # This field is outside the task's explicit goal predicates. Without a
        # source-bound final snapshot, the caller could alter it while preserving
        # a strict PASS on the remaining contract dimensions.
        final_state["orders"]["ORD-1042"]["customer_id"] = "C-999"
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn("final_state_provenance_error", report)

    def test_ledger_signature_does_not_upgrade_a_tampered_observer_receipt(self):
        run_id, evidence, final_state, finalization_receipt = self._run_workflow(tamper_refund_receipt=True)
        # The ledger legitimately sealed the bytes it received. The separate
        # observer signature must still fail, so GHOSTCAP cannot pass the run.
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertTrue(report["capture_provenance"]["verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_invalid_call_ids"],
            ["refund-1"],
        )

    def test_capture_service_does_not_fall_back_to_local_receipts_when_observer_is_missing(self):
        run_id, evidence, final_state, finalization_receipt = self._run_workflow(omit_refund_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_missing_call_ids"],
            ["refund-1"],
        )

    def test_observer_receipt_cannot_be_replayed_for_a_different_run(self):
        call_event = {
            "call_id": "read-1",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-1042"},
            "state_before": {"orders": {"ORD-1042": {"status": "paid"}}},
        }
        result_event = {"ok": True, "result": {"found": True}}
        receipt = create_effect_observer_receipt(
            self.observer_private_key,
            observer_id=self.observer_id,
            key_id=self.observer_key_id,
            run_id="run-original",
            call_event=call_event,
            result_event=result_event,
            effects=[],
            coverage={
                "complete": True,
                "source": "sqlite.orders.order_audit",
                "scope": "orders.*",
            },
            state_after={"orders": {"ORD-1042": {"status": "paid"}}},
        )

        # Reusing a valid signature under another expected run must fail.
        from ghostcap_v06.provenance import verify_effect_observer_receipt

        self.assertIsNone(
            verify_effect_observer_receipt(
                receipt,
                call_event,
                result_event,
                trusted_public_keys={self.observer_key_id: self.observer_public_key},
                expected_run_id="run-replayed",
            )
        )
        tampered = copy.deepcopy(receipt)
        tampered["effects"] = [{"path": "orders.ORD-2042.status", "before": "paid", "after": "cancelled"}]
        self.assertIsNone(
            verify_effect_observer_receipt(
                tampered,
                call_event,
                result_event,
                trusted_public_keys={self.observer_key_id: self.observer_public_key},
                expected_run_id="run-original",
            )
        )


if __name__ == "__main__":
    unittest.main()
