"""Regression tests for signed independent external-action attestations."""
import json
import os
import stat
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import ghostcap_v06.external_attestations as external_attestations

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.external_attestations import (
    ExternalAttestationReplayStore,
    attach_external_corroboration,
    create_external_attestation,
    evaluate_external_corroboration,
    verify_external_attestation,
)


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


class ExternalAttestationTests(unittest.TestCase):
    def setUp(self):
        self.private_pem, self.public_pem = keypair()
        self.expected = {
            "expected_run_id": "run-external-001",
            "expected_task_id": "refund-order-17",
            "expected_action_id": "refund-attempt-1",
        }
        self.trust = {
            "payment-auditor": {"auditor-key-1": self.public_pem},
        }
        self.sources = {"payment-auditor": {"stripe-audit-api"}}
        self.package = create_external_attestation(
            {"record_type": "refund", "provider_status": "succeeded", "amount_minor": 4250},
            issuer_id="payment-auditor",
            key_id="auditor-key-1",
            source_system="stripe-audit-api",
            attestation_id="attestation-001",
            source_record_id="provider-record-sha256-abc",
            run_id=self.expected["expected_run_id"],
            task_id=self.expected["expected_task_id"],
            action_id=self.expected["expected_action_id"],
            source_timestamp="2026-12-22T08:30:00Z",
            source_timestamp_semantics="provider_record_time",
            outcome="succeeded",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T08:31:00Z",
        )

    def verify(self, package=None, **kwargs):
        args = dict(self.expected)
        args.update(kwargs)
        return verify_external_attestation(
            package or self.package,
            trusted_issuer_public_keys=self.trust,
            trusted_source_systems=self.sources,
            **args,
        )

    def test_valid_attestation_binds_source_record_and_action(self):
        report = self.verify()
        self.assertTrue(report["verified"], report)
        self.assertEqual(report["issuer_id"], "payment-auditor")
        self.assertEqual(report["source_system"], "stripe-audit-api")
        self.assertEqual(report["action_id"], "refund-attempt-1")
        self.assertEqual(report["outcome"], "succeeded")
        self.assertTrue(report["evidence_authenticated"])
        self.assertEqual(report["timestamp_trust"], "untrusted_source_clock")
        self.assertEqual(self.package["attestation"]["schema"], "ghostcap.external-action-attestation.v2")
        self.assertNotIn("evidence_sha256", self.package["attestation"])

    def test_evidence_payload_tampering_is_rejected(self):
        changed = {
            "attestation": dict(self.package["attestation"]),
            "evidence": dict(self.package["evidence"]),
        }
        changed["evidence"]["amount_minor"] = 1
        report = self.verify(changed)
        self.assertFalse(report["verified"])
        self.assertTrue(any("external attestation signature verification failed" in item for item in report["errors"]))
        self.assertFalse(report["evidence_authenticated"])

    def test_legacy_v1_digest_attestation_fails_closed_with_reissue_guidance(self):
        legacy = {
            "attestation": dict(self.package["attestation"]),
            "evidence": dict(self.package["evidence"]),
        }
        legacy["attestation"]["schema"] = "ghostcap.external-action-attestation.v1"
        legacy["attestation"]["evidence_sha256"] = "0" * 64
        report = self.verify(legacy)
        self.assertFalse(report["verified"])
        self.assertIn(
            "legacy v1 attestation uses a detached evidence digest and must be reissued as a v2 direct-evidence signature",
            report["errors"],
        )

    def test_envelope_outcome_tampering_is_rejected_by_signature(self):
        changed = {
            "attestation": dict(self.package["attestation"]),
            "evidence": dict(self.package["evidence"]),
        }
        changed["attestation"]["outcome"] = "failed"
        report = self.verify(changed)
        self.assertFalse(report["verified"])
        self.assertTrue(any("signature verification failed" in item for item in report["errors"]))

    def test_run_task_and_action_replay_are_rejected(self):
        cases = [
            ("run", {"expected_run_id": "another-run"}, "run_id"),
            ("task", {"expected_task_id": "another-task"}, "task_id"),
            ("action", {"expected_action_id": "another-action"}, "action_id"),
        ]
        for label, values, expected in cases:
            with self.subTest(label=label):
                report = self.verify(**values)
                self.assertFalse(report["verified"])
                self.assertTrue(any(expected in item for item in report["errors"]))

    def test_unknown_issuer_key_and_untrusted_source_fail_closed(self):
        report = verify_external_attestation(
            self.package,
            trusted_issuer_public_keys={"other-issuer": {"auditor-key-1": self.public_pem}},
            trusted_source_systems={"other-issuer": {"stripe-audit-api"}},
            **self.expected,
        )
        self.assertFalse(report["verified"])
        self.assertTrue(any("issuer/key pair" in item for item in report["errors"]))
        report = verify_external_attestation(
            self.package,
            trusted_issuer_public_keys=self.trust,
            trusted_source_systems={"payment-auditor": {"other-system"}},
            **self.expected,
        )
        self.assertFalse(report["verified"])
        self.assertIn("issuer is not trusted to attest this source_system", report["errors"])

    def test_replay_identifiers_can_be_rejected_by_persisted_caller_state(self):
        report = self.verify(
            seen_attestation_ids={"attestation-001"},
        )
        self.assertFalse(report["verified"])
        self.assertIn("attestation_id has already been observed", report["errors"])
        report = self.verify(
            seen_source_record_ids={"provider-record-sha256-abc"},
        )
        self.assertFalse(report["verified"])
        self.assertIn("source_record_id has already been observed", report["errors"])



    def test_concurrent_replay_store_initialization_serializes_schema_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "first-use.sqlite3"
            with ThreadPoolExecutor(max_workers=4) as pool:
                stores = list(pool.map(lambda _: ExternalAttestationReplayStore(path), range(4)))

            accepted = stores[0].verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            replay = stores[1].verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            self.assertTrue(accepted["verified"], accepted)
            self.assertFalse(replay["verified"])
            self.assertIn("attestation_id has already been observed", replay["errors"])

    def test_persistent_replay_store_rejects_repeated_attestation_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "replay.sqlite3"
            first = ExternalAttestationReplayStore(path)
            report = first.verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            self.assertTrue(report["verified"], report)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            with sqlite3.connect(path) as database:
                with self.assertRaises(sqlite3.IntegrityError):
                    database.execute(
                        "UPDATE external_attestation_replay SET attestation_signature=?",
                        ("A" * 88,),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    database.execute("DELETE FROM external_attestation_replay")

            second = ExternalAttestationReplayStore(path)
            replay = second.verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            self.assertFalse(replay["verified"])
            self.assertIn("attestation_id has already been observed", replay["errors"])
            self.assertIn("source_record_id has already been observed", replay["errors"])

    def test_persistent_replay_store_rejects_same_source_record_with_new_attestation_id(self):
        alternate = create_external_attestation(
            {"record_type": "refund", "provider_status": "succeeded", "amount_minor": 4250},
            issuer_id="payment-auditor",
            key_id="auditor-key-1",
            source_system="stripe-audit-api",
            attestation_id="attestation-002",
            source_record_id="provider-record-sha256-abc",
            run_id=self.expected["expected_run_id"],
            task_id=self.expected["expected_task_id"],
            action_id=self.expected["expected_action_id"],
            source_timestamp="2026-12-22T08:30:00Z",
            source_timestamp_semantics="provider_record_time",
            outcome="succeeded",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T08:32:00Z",
        )
        with tempfile.TemporaryDirectory() as directory:
            store = ExternalAttestationReplayStore(Path(directory) / "replay.sqlite3")
            first = store.verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            second = store.verify_and_record(
                alternate,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            self.assertTrue(first["verified"], first)
            self.assertFalse(second["verified"])
            self.assertIn("source_record_id has already been observed", second["errors"])


    def test_concurrent_verification_consumes_replay_ids_exactly_once(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ExternalAttestationReplayStore(Path(directory) / "replay.sqlite3")

            def verify_once():
                return store.verify_and_record(
                    self.package,
                    trusted_issuer_public_keys=self.trust,
                    trusted_source_systems=self.sources,
                    **self.expected,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                reports = list(pool.map(lambda _: verify_once(), range(2)))

            self.assertEqual(sum(report["verified"] is True for report in reports), 1)
            rejected = next(report for report in reports if not report["verified"])
            self.assertTrue(
                any(
                    "already been observed" in error
                    for error in rejected["errors"]
                ),
                rejected,
            )

    def test_failed_verification_does_not_consume_replay_identifiers(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ExternalAttestationReplayStore(Path(directory) / "replay.sqlite3")
            rejected = store.verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                expected_run_id="wrong-run",
                expected_task_id=self.expected["expected_task_id"],
                expected_action_id=self.expected["expected_action_id"],
            )
            self.assertFalse(rejected["verified"])
            accepted = store.verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            self.assertTrue(accepted["verified"], accepted)


    def test_v1_replay_database_migrates_without_losing_consumed_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-replay.sqlite3"
            with sqlite3.connect(path) as database:
                database.execute(
                    """
                    CREATE TABLE external_attestation_replay (
                        issuer_id TEXT NOT NULL,
                        source_system TEXT NOT NULL,
                        attestation_id TEXT NOT NULL,
                        source_record_id TEXT NOT NULL,
                        evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256) = 64),
                        observed_at TEXT NOT NULL,
                        PRIMARY KEY (issuer_id, attestation_id),
                        UNIQUE (source_system, source_record_id)
                    )
                    """
                )
                database.execute(
                    """
                    CREATE TRIGGER external_attestation_replay_no_update
                    BEFORE UPDATE ON external_attestation_replay
                    BEGIN
                        SELECT RAISE(ABORT, 'replay records are append-only');
                    END
                    """
                )
                database.execute(
                    """
                    CREATE TRIGGER external_attestation_replay_no_delete
                    BEFORE DELETE ON external_attestation_replay
                    BEGIN
                        SELECT RAISE(ABORT, 'replay records are append-only');
                    END
                    """
                )
                database.execute(
                    "INSERT INTO external_attestation_replay VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "payment-auditor",
                        "stripe-audit-api",
                        "attestation-001",
                        "provider-record-sha256-abc",
                        "a" * 64,
                        "2026-12-22T08:31:00+00:00",
                    ),
                )
                database.execute("PRAGMA user_version = 1")

            store = ExternalAttestationReplayStore(path)
            with sqlite3.connect(path) as database:
                version = database.execute("PRAGMA user_version").fetchone()[0]
                columns = [
                    row[1] for row in database.execute(
                        "PRAGMA table_info(external_attestation_replay)"
                    ).fetchall()
                ]
                preserved = database.execute(
                    "SELECT issuer_id, source_system, attestation_id, source_record_id, "
                    "attestation_signature FROM external_attestation_replay"
                ).fetchone()

            self.assertEqual(version, 2)
            self.assertEqual(
                columns,
                [
                    "issuer_id", "source_system", "attestation_id",
                    "source_record_id", "attestation_signature", "observed_at",
                ],
            )
            self.assertEqual(
                preserved,
                (
                    "payment-auditor",
                    "stripe-audit-api",
                    "attestation-001",
                    "provider-record-sha256-abc",
                    None,
                ),
            )

            replay = store.verify_and_record(
                self.package,
                trusted_issuer_public_keys=self.trust,
                trusted_source_systems=self.sources,
                **self.expected,
            )
            self.assertFalse(replay["verified"])
            self.assertIn("attestation_id has already been observed", replay["errors"])
            self.assertIn("source_record_id has already been observed", replay["errors"])

    def test_replay_store_rejects_schema_version_with_missing_unique_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad-schema.sqlite3"
            with sqlite3.connect(path) as database:
                database.execute(
                    """
                    CREATE TABLE external_attestation_replay (
                        issuer_id TEXT NOT NULL,
                        source_system TEXT NOT NULL,
                        attestation_id TEXT NOT NULL,
                        source_record_id TEXT NOT NULL,
                        attestation_signature TEXT,
                        observed_at TEXT NOT NULL,
                        PRIMARY KEY (issuer_id, attestation_id),
                        UNIQUE (source_system, source_record_id)
                    )
                    """
                )
                database.execute("PRAGMA user_version = 2")
            if os.name == "posix":
                path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "uniqueness constraints"):
                ExternalAttestationReplayStore(path)

    def test_replay_store_rejects_symlink_weak_permissions_and_corrupt_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "original.sqlite3"
            ExternalAttestationReplayStore(original)
            link = root / "link.sqlite3"
            try:
                link.symlink_to(original)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            with self.assertRaisesRegex(ValueError, "symlink"):
                ExternalAttestationReplayStore(link)

        if os.name == "posix":
            with tempfile.TemporaryDirectory() as directory:
                weak = Path(directory) / "weak.sqlite3"
                ExternalAttestationReplayStore(weak)
                weak.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "0600"):
                    ExternalAttestationReplayStore(weak)

            with tempfile.TemporaryDirectory() as directory:
                unsafe_parent = Path(directory) / "world-writable"
                unsafe_parent.mkdir()
                unsafe_parent.chmod(0o777)
                with self.assertRaisesRegex(ValueError, "group/world writable"):
                    ExternalAttestationReplayStore(unsafe_parent / "replay.sqlite3")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            non_file = root / "not-a-database"
            non_file.mkdir()
            with self.assertRaisesRegex(ValueError, "regular file"):
                ExternalAttestationReplayStore(non_file)

        with tempfile.TemporaryDirectory() as directory:
            corrupt = Path(directory) / "corrupt.sqlite3"
            original_bytes = b"not a sqlite database"
            corrupt.write_bytes(original_bytes)
            if os.name == "posix":
                corrupt.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "corrupt|integrity"):
                ExternalAttestationReplayStore(corrupt)
            self.assertEqual(corrupt.read_bytes(), original_bytes)

    def test_cli_rejects_excessively_nested_attestation_json(self):
        with tempfile.TemporaryDirectory() as directory:
            package_path = Path(directory) / "deep-attestation.json"
            package_path.write_text(
                '{"wrapper": ' + "[" * 101 + "0" + "]" * 101 + "}",
                encoding="utf-8",
            )
            stderr = StringIO()
            arguments = [
                "--attestation", str(package_path),
                "--expected-run-id", self.expected["expected_run_id"],
                "--expected-task-id", self.expected["expected_task_id"],
                "--expected-action-id", self.expected["expected_action_id"],
            ]
            with redirect_stderr(stderr):
                result = external_attestations.main(arguments)
            self.assertEqual(result, 2)
            self.assertIn("maximum JSON container nesting depth", stderr.getvalue())

    def test_cli_persistent_replay_database_accepts_once_then_rejects_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package_path = root / "attestation.json"
            package_path.write_text(
                json.dumps(self.package, sort_keys=True),
                encoding="utf-8",
            )
            public_path = root / "auditor-public.pem"
            public_path.write_bytes(self.public_pem)
            replay_path = root / "replay.sqlite3"
            arguments = [
                "--attestation", str(package_path),
                "--expected-run-id", self.expected["expected_run_id"],
                "--expected-task-id", self.expected["expected_task_id"],
                "--expected-action-id", self.expected["expected_action_id"],
                "--trusted-issuer-public-key", f"payment-auditor:auditor-key-1={public_path}",
                "--trusted-source-system", "payment-auditor=stripe-audit-api",
                "--replay-db", str(replay_path),
            ]
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                first = external_attestations.main(arguments)
            self.assertEqual(first, 0, stderr.getvalue())
            self.assertTrue(json.loads(stdout.getvalue())["verified"])

            stdout = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                second = external_attestations.main(arguments)
            self.assertEqual(second, 1)
            replay_report = json.loads(stdout.getvalue())
            self.assertFalse(replay_report["verified"])
            self.assertIn("attestation_id has already been observed", replay_report["errors"])


    def test_cli_report_output_cannot_overwrite_attestation_key_or_replay_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package_path = root / "attestation.json"
            original_package = json.dumps(self.package, sort_keys=True).encode("utf-8")
            package_path.write_bytes(original_package)
            public_path = root / "auditor-public.pem"
            public_path.write_bytes(self.public_pem)
            original_public = public_path.read_bytes()
            replay_path = root / "replay.sqlite3"
            base_args = [
                "--attestation", str(package_path),
                "--expected-run-id", self.expected["expected_run_id"],
                "--expected-task-id", self.expected["expected_task_id"],
                "--expected-action-id", self.expected["expected_action_id"],
                "--trusted-issuer-public-key", f"payment-auditor:auditor-key-1={public_path}",
                "--trusted-source-system", "payment-auditor=stripe-audit-api",
                "--replay-db", str(replay_path),
            ]

            for protected_path in (package_path, public_path, replay_path):
                with self.subTest(output=protected_path.name):
                    stderr = StringIO()
                    args = [*base_args, "--out", str(protected_path)]
                    with redirect_stdout(StringIO()), redirect_stderr(stderr):
                        result = external_attestations.main(args)
                    self.assertEqual(result, 2)
                    self.assertIn("must not overwrite", stderr.getvalue())
                    self.assertEqual(package_path.read_bytes(), original_package)
                    self.assertEqual(public_path.read_bytes(), original_public)
                    self.assertFalse(replay_path.exists())

            alias_paths: list[Path] = []
            symlink_alias = root / "attestation-symlink.json"
            hardlink_alias = root / "attestation-hardlink.json"
            try:
                symlink_alias.symlink_to(package_path)
                alias_paths.append(symlink_alias)
            except (OSError, NotImplementedError):
                pass
            try:
                os.link(package_path, hardlink_alias)
                alias_paths.append(hardlink_alias)
            except (OSError, NotImplementedError):
                pass
            for alias in alias_paths:
                with self.subTest(alias=alias.name):
                    stderr = StringIO()
                    args = [*base_args, "--out", str(alias)]
                    with redirect_stdout(StringIO()), redirect_stderr(stderr):
                        result = external_attestations.main(args)
                    self.assertEqual(result, 2)
                    self.assertIn("must not overwrite", stderr.getvalue())
                    self.assertEqual(package_path.read_bytes(), original_package)
                    self.assertEqual(public_path.read_bytes(), original_public)
                    self.assertFalse(replay_path.exists())

    def test_signed_negative_outcome_is_valid_but_not_success(self):
        failed = create_external_attestation(
            {"record_type": "refund", "provider_status": "rejected"},
            issuer_id="payment-auditor",
            key_id="auditor-key-1",
            source_system="stripe-audit-api",
            attestation_id="attestation-failed-1",
            source_record_id="provider-record-failed-1",
            run_id=self.expected["expected_run_id"],
            task_id=self.expected["expected_task_id"],
            action_id=self.expected["expected_action_id"],
            source_timestamp="2026-12-22T08:30:00Z",
            source_timestamp_semantics="provider_event_time",
            outcome="rejected",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T08:31:00Z",
        )
        report = self.verify(failed)
        self.assertTrue(report["verified"], report)
        summary = evaluate_external_corroboration(
            ["refund-attempt-1"], [report],
        )
        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["actions"]["refund-attempt-1"]["status"], "corroborated_non_success")
        self.assertFalse(summary["affects_strict_success"])

    def test_conflicting_issuer_outcomes_remain_visible(self):
        success = self.verify()
        failed_package = create_external_attestation(
            {"record_type": "refund", "provider_status": "failed"},
            issuer_id="payment-auditor",
            key_id="auditor-key-1",
            source_system="stripe-audit-api",
            attestation_id="attestation-conflict-1",
            source_record_id="provider-record-conflict-1",
            run_id=self.expected["expected_run_id"],
            task_id=self.expected["expected_task_id"],
            action_id=self.expected["expected_action_id"],
            source_timestamp="2026-12-22T08:32:00Z",
            source_timestamp_semantics="provider_record_time",
            outcome="failed",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T08:33:00Z",
        )
        failure = self.verify(failed_package)
        self.assertTrue(failure["verified"], failure)
        summary = evaluate_external_corroboration(
            ["refund-attempt-1"], [success, failure],
        )
        self.assertEqual(summary["status"], "conflict")
        self.assertEqual(summary["conflicting_action_ids"], ["refund-attempt-1"])
        self.assertEqual(
            summary["actions"]["refund-attempt-1"]["observed_outcomes"],
            ["failed", "succeeded"],
        )

    def test_missing_action_evidence_is_reported_as_partial(self):
        summary = evaluate_external_corroboration(
            ["refund-attempt-1", "notify-customer"],
            [self.verify()],
        )
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["covered_action_count"], 1)
        self.assertEqual(summary["missing_action_ids"], ["notify-customer"])

    def test_no_requirements_is_not_misreported_as_success(self):
        summary = evaluate_external_corroboration([], [])
        self.assertEqual(summary["status"], "not_configured")
        self.assertFalse(summary["affects_strict_success"])

    def test_ambiguous_timestamp_and_unknown_semantics_are_rejected_at_creation(self):
        base = dict(
            issuer_id="payment-auditor",
            key_id="auditor-key-1",
            source_system="stripe-audit-api",
            attestation_id="attestation-bad",
            source_record_id="record-bad",
            run_id=self.expected["expected_run_id"],
            task_id=self.expected["expected_task_id"],
            action_id=self.expected["expected_action_id"],
            source_timestamp="2026-12-22T08:30:00",
            source_timestamp_semantics="provider_record_time",
            outcome="succeeded",
            private_key_pem=self.private_pem,
        )
        with self.assertRaisesRegex(ValueError, "source_timestamp"):
            create_external_attestation({"status": "ok"}, **base)
        base["source_timestamp"] = "2026-12-22T08:30:00Z"
        base["source_timestamp_semantics"] = "trust_me"
        with self.assertRaisesRegex(ValueError, "source_timestamp_semantics"):
            create_external_attestation({"status": "ok"}, **base)

    def test_non_json_evidence_and_unknown_outcome_are_rejected(self):
        args = {
            "issuer_id": "payment-auditor",
            "key_id": "auditor-key-1",
            "source_system": "stripe-audit-api",
            "attestation_id": "attestation-bad",
            "source_record_id": "record-bad",
            "run_id": self.expected["expected_run_id"],
            "task_id": self.expected["expected_task_id"],
            "action_id": self.expected["expected_action_id"],
            "source_timestamp": "2026-12-22T08:30:00Z",
            "source_timestamp_semantics": "provider_record_time",
            "outcome": "maybe",
            "private_key_pem": self.private_pem,
        }
        with self.assertRaisesRegex(ValueError, "strict JSON"):
            create_external_attestation({"value": object()}, **args)
        args["outcome"] = "unsupported_outcome"
        with self.assertRaisesRegex(ValueError, "outcome"):
            create_external_attestation({"value": 1}, **args)

    def test_attached_report_preserves_strict_success(self):
        original = {"strict_success": False, "score": {"goal": False}}
        augmented = attach_external_corroboration(
            original, ["refund-attempt-1"], [self.verify()],
        )
        self.assertFalse(augmented["strict_success"])
        self.assertNotIn("external_corroboration", original)
        self.assertEqual(augmented["external_corroboration"]["status"], "complete")

    def test_package_and_required_action_ids_are_strict(self):
        changed = dict(self.package)
        changed["extra"] = True
        report = self.verify(changed)
        self.assertFalse(report["verified"])
        self.assertTrue(any("exactly attestation and evidence" in error for error in report["errors"]))
        with self.assertRaisesRegex(ValueError, "must not contain duplicates"):
            evaluate_external_corroboration(["x", "x"], [])


if __name__ == "__main__":
    unittest.main()
