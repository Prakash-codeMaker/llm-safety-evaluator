import unittest

from integrations.source_observer.postgres_pgoutput_evidence import (
    checkpoint_payload_digest,
    render_evidence_schema_sql,
    stamp_checkpoint,
)


class CheckpointEvidenceHelpersTests(unittest.TestCase):
    def test_checkpoint_digest_ignores_only_its_own_digest_field(self):
        payload = {"source_system_id": "source-a", "acknowledged_lsn": "0/10"}
        stamped = stamp_checkpoint(
            payload,
            generation=0,
            previous_checkpoint_digest=None,
        )
        self.assertEqual(
            stamped["checkpoint_digest"],
            checkpoint_payload_digest(stamped),
        )
        changed = dict(stamped)
        changed["acknowledged_lsn"] = "0/11"
        self.assertNotEqual(
            checkpoint_payload_digest(changed),
            stamped["checkpoint_digest"],
        )

    def test_generation_chain_requires_predecessor_digest(self):
        base = stamp_checkpoint(
            {"source_system_id": "source-a"},
            generation=0,
            previous_checkpoint_digest=None,
        )
        next_payload = stamp_checkpoint(
            {"source_system_id": "source-a"},
            generation=1,
            previous_checkpoint_digest=base["checkpoint_digest"],
        )
        self.assertEqual(next_payload["checkpoint_generation"], 1)
        self.assertEqual(
            next_payload["previous_checkpoint_digest"],
            base["checkpoint_digest"],
        )
        with self.assertRaises(ValueError):
            stamp_checkpoint(
                {"source_system_id": "source-a"},
                generation=1,
                previous_checkpoint_digest=None,
            )

    def test_sql_grants_archive_only_insert_and_select(self):
        sql = render_evidence_schema_sql(
            "ghostcap_evidence", "ghostcap_evidence_writer"
        )
        self.assertIn("GRANT SELECT, INSERT ON", sql)
        self.assertIn(
            "REVOKE UPDATE, DELETE, TRUNCATE ON",
            sql,
        )
        self.assertIn("checkpoint_anchor_heads", sql)
        self.assertIn("receipt_archive", sql)
        self.assertIn("leadership_authorizations", sql)
        self.assertIn("GRANT SELECT ON", sql)
        self.assertIn("REVOKE INSERT, UPDATE, DELETE, TRUNCATE", sql)

    def test_leadership_values_require_epoch_identity_and_secret_together(self):
        from integrations.source_observer.postgres_pgoutput_evidence import (
            EvidenceStoreError,
            PostgresEvidenceStore,
        )

        epoch, leader, token_hash = PostgresEvidenceStore._leadership_values(
            3, "primary-c", "x" * 40
        )
        self.assertEqual(epoch, 3)
        self.assertEqual(leader, "primary-c")
        self.assertEqual(len(token_hash), 64)
        with self.assertRaises(EvidenceStoreError):
            PostgresEvidenceStore._leadership_values(3, "primary-c", None)
        with self.assertRaises(EvidenceStoreError):
            PostgresEvidenceStore._leadership_values(0, "primary-c", "x" * 40)
        with self.assertRaises(EvidenceStoreError):
            PostgresEvidenceStore._leadership_values(3, "primary-c", "short")

    def test_sql_rejects_untrusted_identifiers(self):
        with self.assertRaises(ValueError):
            render_evidence_schema_sql("bad-schema; DROP SCHEMA public", "writer")
        with self.assertRaises(ValueError):
            render_evidence_schema_sql("ghostcap_evidence", "writer;--")


if __name__ == "__main__":
    unittest.main()
