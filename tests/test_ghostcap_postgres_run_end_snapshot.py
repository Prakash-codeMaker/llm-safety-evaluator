"""Fail-closed regressions for independently signed run-finalization evidence."""
from __future__ import annotations

import unittest

from test_ghostcap_postgres_observer import PostgresObserverProcessTests


class PostgresRunEndSnapshotChallenge(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Reuse the disposable PostgreSQL 16 fixture and separate observer process.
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

    def test_stale_per_call_snapshot_cannot_pass_when_write_precedes_finalization(self):
        h = self.harness
        run_id, evidence, stale_per_call_snapshot, finalization_receipt = h._run_refund(
            mutate_before_finalize=True
        )

        # The caller still has the older signed per-call state, but the
        # authoritative row changed before the run-finalization boundary.
        self.assertIsNone(finalization_receipt)
        live_state = h._snapshot(h.app_dsn)
        self.assertEqual(live_state["orders"]["ORD-1042"]["status"], "paid")
        self.assertEqual(stale_per_call_snapshot["orders"]["ORD-1042"]["status"], "refunded")

        # The old snapshot would satisfy the goal predicate; strict PASS is
        # nevertheless impossible because the observer refused to finalize
        # across the unobserved audit watermark change.
        report = h._score(run_id, evidence, stale_per_call_snapshot, finalization_receipt)
        self.assertTrue(report["goal_state_satisfied"], report)
        self.assertFalse(report["final_state_provenance_verified"], report)
        self.assertFalse(report["strict_success"], report)
        self.assertIn("run-finalization receipt", report["final_state_provenance_error"])


if __name__ == "__main__":
    unittest.main()
