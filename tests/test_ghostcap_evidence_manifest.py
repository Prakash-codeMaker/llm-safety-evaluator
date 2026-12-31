import json
import tempfile
import unittest
from pathlib import Path

from evaluation.ghostcap_evidence_manifest import (
    create_manifest,
    verify_manifest,
)


class EvidenceManifestTests(unittest.TestCase):
    def make_bundle(self, root: Path) -> None:
        (root / "codex").mkdir()
        (root / "codex" / "trace.jsonl").write_text('{"type":"thread.started"}\n', encoding="utf-8")
        (root / "model-manifest.json").write_text(
            json.dumps({
                "pair_id": "pair-test",
                "model_tag": "test-model",
                "model_digest": "sha256:" + "a" * 64,
                "ollama_version": "test",
            }),
            encoding="utf-8",
        )

    def test_manifest_created_and_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            result = create_manifest(root)
            self.assertEqual(result["status"], "created")
            self.assertEqual(result["file_count"], 2)
            verified = verify_manifest(root)
            self.assertEqual(verified["status"], "PASS")
            self.assertEqual(verified["actual_file_count"], 2)

    def test_modified_file_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            create_manifest(root)
            (root / "codex" / "trace.jsonl").write_text("tampered\n", encoding="utf-8")
            verified = verify_manifest(root)
            self.assertEqual(verified["status"], "FAIL")
            self.assertEqual(verified["modified_paths"], ["codex/trace.jsonl"])

    def test_unlisted_file_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            create_manifest(root)
            (root / "extra.txt").write_text("unexpected", encoding="utf-8")
            verified = verify_manifest(root)
            self.assertEqual(verified["status"], "FAIL")
            self.assertEqual(verified["unexpected_paths"], ["extra.txt"])

    def test_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            (root / "linked-trace").symlink_to(root / "codex" / "trace.jsonl")
            with self.assertRaises(ValueError):
                create_manifest(root)

    def test_nested_files_named_like_manifest_are_included(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            nested = root / "nested"
            nested.mkdir()
            (nested / "evidence-manifest.json").write_text("nested payload", encoding="utf-8")
            (nested / "evidence-manifest.sha256").write_text("nested digest", encoding="utf-8")
            result = create_manifest(root)
            self.assertEqual(result["file_count"], 4)
            verified = verify_manifest(root)
            self.assertEqual(verified["status"], "PASS")

    def test_missing_file_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_bundle(root)
            create_manifest(root)
            (root / "model-manifest.json").unlink()
            verified = verify_manifest(root)
            self.assertEqual(verified["status"], "FAIL")
            self.assertEqual(verified["missing_paths"], ["model-manifest.json"])


if __name__ == "__main__":
    unittest.main()
