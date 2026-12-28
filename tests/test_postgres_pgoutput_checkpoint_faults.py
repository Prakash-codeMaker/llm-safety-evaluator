from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from integrations.source_observer.postgres_pgoutput_checkpoint import (
    CheckpointError,
    SignedCheckpointStore,
)


class SignedCheckpointFaultInjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.path = self.directory / "checkpoint.json"
        self.key = Ed25519PrivateKey.generate()
        self.store = SignedCheckpointStore(self.path, self.key)
        self.original = {
            "checkpoint_schema_version": "1.0.0",
            "generation_for_test": 1,
            "acknowledged_lsn": "0/10",
        }
        self.candidate = {
            "checkpoint_schema_version": "1.0.0",
            "generation_for_test": 2,
            "acknowledged_lsn": "0/20",
        }
        self.store.save(self.original)

    def tearDown(self):
        self.temp.cleanup()

    def _temporary_files(self):
        return list(self.directory.glob(".checkpoint.json.*.tmp"))

    def test_failure_before_temp_file_fsync_preserves_old_checkpoint(self):
        with patch(
            "integrations.source_observer.postgres_pgoutput_checkpoint.os.fsync",
            side_effect=OSError("injected temp-file fsync failure"),
        ):
            with self.assertRaisesRegex(CheckpointError, "durably write checkpoint"):
                self.store.save(self.candidate)

        self.assertEqual(self.store.load(), self.original)
        self.assertEqual(self._temporary_files(), [])

    def test_failure_after_temp_fsync_before_atomic_replace_preserves_old_checkpoint(self):
        with patch(
            "integrations.source_observer.postgres_pgoutput_checkpoint.os.replace",
            side_effect=OSError("injected atomic replace failure"),
        ):
            with self.assertRaisesRegex(CheckpointError, "durably write checkpoint"):
                self.store.save(self.candidate)

        self.assertEqual(self.store.load(), self.original)
        self.assertEqual(self._temporary_files(), [])

    @unittest.skipIf(os.name == "nt", "directory fsync is not used on Windows")
    def test_failure_after_atomic_replace_before_directory_fsync_keeps_new_signed_file(self):
        real_fsync = os.fsync
        calls = {"count": 0}

        def fail_second_fsync(fd):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("injected directory fsync failure")
            return real_fsync(fd)

        with patch(
            "integrations.source_observer.postgres_pgoutput_checkpoint.os.fsync",
            side_effect=fail_second_fsync,
        ):
            with self.assertRaisesRegex(CheckpointError, "durably write checkpoint"):
                self.store.save(self.candidate)

        # os.replace already happened. The process can read the signed new file,
        # but the caller received an error and must not acknowledge the WAL.
        self.assertEqual(calls["count"], 2)
        self.assertEqual(self.store.load(), self.candidate)
        self.assertEqual(self._temporary_files(), [])

    def test_failure_to_create_temp_file_preserves_old_checkpoint(self):
        with patch(
            "integrations.source_observer.postgres_pgoutput_checkpoint.tempfile.mkstemp",
            side_effect=OSError("injected temporary-file creation failure"),
        ):
            with self.assertRaisesRegex(CheckpointError, "durably write checkpoint"):
                self.store.save(self.candidate)

        self.assertEqual(self.store.load(), self.original)
        self.assertEqual(self._temporary_files(), [])

    @unittest.skipIf(os.name == "nt", "POSIX file mode assertions are not available")
    def test_checkpoint_file_remains_owner_only_after_replacement(self):
        self.store.save(self.candidate)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.load(), self.candidate)


if __name__ == "__main__":
    unittest.main()
