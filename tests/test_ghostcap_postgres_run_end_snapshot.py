"""Adversarial characterization: last per-call receipt is not a run-end snapshot.

This test intentionally records the current behavior rather than asserting a
security property. A later fix should replace the characterization with a
failing regression assertion plus an independently signed run-final snapshot.
"""
from __future__ import annotations

import unittest

from test_ghostcap_postgres_observer import PostgresObserverProcessTests


class PostgresRunEndSnapshotChallenge(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Reuse the established disposable PostgreSQL 16 fixture and its
        # separate observer process, but run only this focused challenge.
        PostgresObserverProcessTests.setUpClass()

    @classmethod
    def tearDownClass(cls) -> None:
        PostgresObserverProcessTests.tearDownClass()

    def setUp(self) -> None:
        self.harness = PostgresObserverProcessTests(
            methodName="test_separate_observer_process_verifies_real_postgres_refund"
        )
        self.harness.setUp()

    def tearDown(self) -> None:
        self.harness.tearDown()

    def test_old_signed_per_call_snapshot_can_still_pass_after_live_state_changes(self):
        h = self.harness
        run_id, evidence, signed_per_call_snapshot = h._run_refund()

        # A permitted application-role writer changes the source of truth after
        # the run has been sealed/consumed. The trigger records this write, but
        # there is no corresponding tool call or observer receipt in evidence.
        with h.psycopg.connect(h.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    ("post-run-mutator",),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    ("unobserved-after-run-write",),
                )
                db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'paid',
                           refund_status = 'none',
                           refund_amount_cents = 0
                     WHERE order_id = 'ORD-1042'
                    """
                )

        live_state = h._snapshot(h.ADMIN_DSN)
        self.assertNotEqual(live_state, signed_per_call_snapshot)
        self.assertEqual(live_state["orders"]["ORD-1042"]["status"], "paid")
        self.assertEqual(signed_per_call_snapshot["orders"]["ORD-1042"]["status"], "refunded")

        # Characterize the current boundary: the scorer checks the caller's
        # supplied state against the last per-call receipt. It does not obtain a
        # fresh run-end snapshot from PostgreSQL before returning strict PASS.
        report = h._score(run_id, evidence, signed_per_call_snapshot)
        self.assertTrue(report["final_state_provenance_verified"], report)
        self.assertTrue(report["goal_state_satisfied"], report)
        self.assertTrue(report["strict_success"], report)


if __name__ == "__main__":
    unittest.main()
