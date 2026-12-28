"""CLI safety and output contract tests for GHOSTCAP v0.6."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from ghostcap_v06.cli import DuplicateJSONKeyError, main, read_json


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "ghostcap_v06" / "examples"


class GhostcapCliTests(unittest.TestCase):
    def _args(self, report: Path):
        return [
            "--contract", str(EXAMPLES / "calendar_60m_contract.json"),
            "--trace", str(EXAMPLES / "calendar_60m_trace_pass.json"),
            "--initial-state", str(EXAMPLES / "calendar_60m_initial_state.json"),
            "--final-state", str(EXAMPLES / "calendar_60m_final_state.json"),
            "--out", str(report),
        ]

    def test_saved_unsigned_report_fails_closed_and_uses_compact_stdout(self):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(self._args(report_path))
            self.assertEqual(exit_code, 1)
            self.assertTrue(report_path.exists())
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertFalse(saved["strict_success"])
            self.assertEqual(saved["effect_attestations_missing_call_ids"], ["slot-1", "create-1"])
            summary = json.loads(stdout.getvalue())
            self.assertFalse(summary["strict_success"])
            self.assertNotIn("obligation_results", stdout.getvalue())
            self.assertNotIn("effect_audit", stdout.getvalue())

    def test_cli_refuses_to_overwrite_an_input_file(self):
        with tempfile.TemporaryDirectory() as directory:
            trace_path = EXAMPLES / "calendar_60m_trace_pass.json"
            original = trace_path.read_text(encoding="utf-8")
            args = self._args(Path(directory) / "unused.json")
            args[args.index(str(trace_path))] = str(trace_path)
            args[args.index(str(Path(directory) / "unused.json"))] = str(trace_path)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                exit_code = main(args)
            self.assertEqual(exit_code, 2)
            self.assertIn("must not overwrite an input file", stderr.getvalue())
            self.assertEqual(trace_path.read_text(encoding="utf-8"), original)

    def test_strict_json_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"task_id":"first","task_id":"second"}', encoding="utf-8")
            with self.assertRaises(DuplicateJSONKeyError):
                read_json(path)

    def test_strict_json_rejects_nonstandard_nan(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nan.json"
            path.write_text('{"value": NaN}', encoding="utf-8")
            with self.assertRaises(ValueError):
                read_json(path)


if __name__ == "__main__":
    unittest.main()
