import unittest

from integrations.source_observer.postgres_pgoutput_wal_health import (
    evaluate_slot_health,
    parse_lsn,
)


BASE = {
    "server_version_num": 160000,
    "database_name": "gcapdb",
    "source_system_id": "ghostcap-postgres-pgoutput:test",
    "current_wal_lsn": "0/00000100",
    "max_slot_wal_keep_size": "1GB",
    "wal_status_supported": True,
    "safe_wal_size_supported": True,
    "slot": {
        "slot_name": "gcap_slot",
        "plugin": "pgoutput",
        "slot_type": "logical",
        "database": "gcapdb",
        "temporary": False,
        "active": False,
        "restart_lsn": "0/00000010",
        "confirmed_flush_lsn": "0/00000080",
        "wal_status": "reserved",
        "safe_wal_size": 1024 * 1024,
    },
}


class WalHealthTests(unittest.TestCase):
    def evaluate(self, snapshot=None, **kwargs):
        return evaluate_slot_health(
            snapshot or BASE,
            expected_slot_name="gcap_slot",
            expected_database_name="gcapdb",
            expected_source_system_id="ghostcap-postgres-pgoutput:test",
            acknowledged_lsn="0/00000080",
            watermark_lsn="0/00000090",
            **kwargs,
        )

    def test_healthy_slot(self):
        self.assertEqual(self.evaluate()["status"], "healthy")

    def test_lost_slot_fails_closed(self):
        snap = {**BASE, "slot": {**BASE["slot"], "wal_status": "lost"}}
        report = self.evaluate(snap)
        self.assertEqual(report["status"], "failed")
        self.assertIn("wal_status_lost", report["issues"])

    def test_unreserved_slot_is_critical(self):
        snap = {**BASE, "slot": {**BASE["slot"], "wal_status": "unreserved"}}
        self.assertEqual(self.evaluate(snap)["status"], "critical")

    def test_unexpected_consumer_fails(self):
        snap = {**BASE, "slot": {**BASE["slot"], "active": True}}
        self.assertIn("slot_has_unexpected_active_consumer", self.evaluate(snap)["issues"])

    def test_slot_ahead_of_signed_watermark_fails(self):
        snap = {**BASE, "slot": {**BASE["slot"], "confirmed_flush_lsn": "0/000000A0"}}
        self.assertIn("slot_cursor_ahead_of_signed_watermark", self.evaluate(snap)["issues"])

    def test_checkpoint_ahead_of_slot_is_recoverable_warning(self):
        snap = {**BASE, "slot": {**BASE["slot"], "confirmed_flush_lsn": "0/00000070"}}
        report = self.evaluate(snap)
        self.assertEqual(report["status"], "warning")
        self.assertIn("slot_behind_durable_checkpoint_recovery_required", report["issues"])

    def test_safe_wal_threshold_is_operator_configured(self):
        report = self.evaluate(min_safe_wal_bytes=2 * 1024 * 1024)
        self.assertEqual(report["status"], "critical")
        self.assertIn("safe_wal_size_below_operator_threshold", report["issues"])

    def test_safe_wal_size_can_be_absent(self):
        snap = {**BASE, "safe_wal_size_supported": False}
        report = self.evaluate(snap)
        self.assertTrue(report["ok"])
        self.assertIsNone(report["safe_wal_size_bytes"])

    def test_missing_slot_fails(self):
        snap = {**BASE, "slot": None}
        self.assertIn("slot_missing", self.evaluate(snap)["issues"])

    def test_lsn_parser(self):
        self.assertEqual(parse_lsn("0/00000010"), 16)
        with self.assertRaises(ValueError):
            parse_lsn("not-an-lsn")


if __name__ == "__main__":
    unittest.main()
