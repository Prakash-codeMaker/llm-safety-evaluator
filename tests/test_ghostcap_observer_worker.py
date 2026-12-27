"""Regression tests for protected observer worker configuration and key reads."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ghostcap_v06.observer_gateway import ObserverValidationError
from ghostcap_v06.observer_worker import _load_private_key, _read_config


class ObserverWorkerProtectedFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _config(self):
        return {
            "database_path": str(self.root / "events.sqlite3"),
            "private_key_path": str(self.root / "observer.pem"),
            "observer_id": "observer-test",
            "key_id": "observer-test-key",
            "run_id_env": "GHOSTCAP_RUN_ID",
            "nonce_env": "GHOSTCAP_NONCE",
            "producer_token_env": "GHOSTCAP_PRODUCER_TOKEN",
            "controller_token_env": "GHOSTCAP_CONTROLLER_TOKEN",
            "tools": {"lookup": "example_tools:lookup"},
            "host": "127.0.0.1",
            "port": 8765,
        }

    def _write_config(self, path: Path, config=None):
        path.write_text(json.dumps(self._config() if config is None else config), encoding="utf-8")
        if os.name == "posix":
            path.chmod(0o600)
        return path

    def test_valid_config_and_private_key_are_read(self):
        config_path = self._write_config(self.root / "worker.json")
        key_path = self.root / "observer.pem"
        key_path.write_bytes(b"synthetic-private-key-material")
        if os.name == "posix":
            key_path.chmod(0o600)

        self.assertEqual(_read_config(config_path), self._config())
        self.assertEqual(_load_private_key(key_path), b"synthetic-private-key-material")

    @unittest.skipUnless(os.name == "posix", "POSIX permission checks are platform-specific")
    def test_config_rejects_group_or_world_writable_file(self):
        path = self._write_config(self.root / "worker.json")
        path.chmod(0o666)
        with self.assertRaisesRegex(ObserverValidationError, "group/world writable"):
            _read_config(path)

    @unittest.skipUnless(os.name == "posix", "POSIX permission checks are platform-specific")
    def test_private_key_rejects_group_or_world_access(self):
        path = self.root / "observer.pem"
        path.write_bytes(b"synthetic-private-key-material")
        path.chmod(0o640)
        with self.assertRaisesRegex(ObserverValidationError, "0600 or stricter"):
            _load_private_key(path)

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "requires O_NOFOLLOW")
    def test_config_and_private_key_reject_symlink_paths(self):
        config_target = self._write_config(self.root / "worker-target.json")
        config_link = self.root / "worker-link.json"
        config_link.symlink_to(config_target)
        with self.assertRaises(ObserverValidationError):
            _read_config(config_link)

        key_target = self.root / "key-target.pem"
        key_target.write_bytes(b"synthetic-private-key-material")
        if os.name == "posix":
            key_target.chmod(0o600)
        key_link = self.root / "key-link.pem"
        key_link.symlink_to(key_target)
        with self.assertRaises(ObserverValidationError):
            _load_private_key(key_link)

    def test_config_and_private_key_reads_are_size_bounded(self):
        config_path = self.root / "oversized-worker.json"
        config_path.write_bytes(b"{" + (b" " * (1024 * 1024)))
        if os.name == "posix":
            config_path.chmod(0o600)
        with self.assertRaisesRegex(ObserverValidationError, "between 1 byte"):
            _read_config(config_path)

        key_path = self.root / "oversized-observer.pem"
        key_path.write_bytes(b"x" * (64 * 1024 + 1))
        if os.name == "posix":
            key_path.chmod(0o600)
        with self.assertRaisesRegex(ObserverValidationError, "between 1 byte"):
            _load_private_key(key_path)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX named pipes")
    def test_protected_reader_rejects_fifo_without_blocking(self):
        fifo_path = self.root / "worker.fifo"
        os.mkfifo(fifo_path)
        with self.assertRaisesRegex(ObserverValidationError, "regular file"):
            _read_config(fifo_path)

    def test_private_key_read_rejects_same_size_concurrent_mutation(self):
        key_path = self.root / "observer.pem"
        original = b"A" * 128
        replacement = b"B" * 128
        key_path.write_bytes(original)
        if os.name == "posix":
            key_path.chmod(0o600)

        real_fdopen = os.fdopen

        def mutate_after_open(descriptor, mode):
            handle = real_fdopen(descriptor, mode)
            key_path.write_bytes(replacement)
            if os.name == "posix":
                key_path.chmod(0o600)
            return handle

        with patch("ghostcap_v06.observer_worker.os.fdopen", side_effect=mutate_after_open):
            with self.assertRaisesRegex(ObserverValidationError, "changed or exceeded"):
                _load_private_key(key_path)


if __name__ == "__main__":
    unittest.main()
