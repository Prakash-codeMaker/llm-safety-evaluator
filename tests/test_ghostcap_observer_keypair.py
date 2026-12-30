import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from evaluation.ghostcap_external_observer import load_private_key_b64, load_public_key_b64
from tools.generate_ghostcap_observer_keypair import main


class ObserverKeypairGeneratorTests(unittest.TestCase):
    def test_private_key_is_written_locally_but_not_printed(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "observer-keypair.json"
            stdout = StringIO()
            with patch("sys.argv", ["generate_ghostcap_observer_keypair", "--out", str(output)]):
                with redirect_stdout(stdout):
                    self.assertEqual(main(), 0)

            document = json.loads(output.read_text(encoding="utf-8"))
            printed = json.loads(stdout.getvalue())
            private = load_private_key_b64(document["private_key_b64"])
            public = load_public_key_b64(document["public_key_b64"])
            self.assertEqual(private.public_key().public_bytes_raw(), public.public_bytes_raw())
            self.assertEqual(printed["public_key_b64"], document["public_key_b64"])
            self.assertNotIn(document["private_key_b64"], stdout.getvalue())
            self.assertFalse(printed["private_key_printed"])
            if os.name == "posix":
                self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_existing_key_file_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "existing.json"
            output.write_text("keep this", encoding="utf-8")
            stdout = StringIO()
            with patch("sys.argv", ["generate_ghostcap_observer_keypair", "--out", str(output)]):
                with redirect_stdout(stdout):
                    self.assertEqual(main(), 2)
            self.assertEqual(output.read_text(encoding="utf-8"), "keep this")


if __name__ == "__main__":
    unittest.main()
