"""CLI safety and output contract tests for GHOSTCAP v0.6."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ghostcap_v06 import trace_sha256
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

    def test_saved_report_uses_private_file_and_compact_stdout(self):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(self._args(report_path))
            self.assertEqual(exit_code, 0)
            self.assertTrue(report_path.exists())
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["strict_success"])
            summary = json.loads(stdout.getvalue())
            self.assertTrue(summary["strict_success"])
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

    def test_strict_json_normalizes_decoder_recursion_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ordinary.json"
            path.write_text('{"value": 1}', encoding="utf-8")
            with patch(
                "ghostcap_v06.strict_json.json.loads",
                side_effect=RecursionError("simulated decoder recursion failure"),
            ):
                with self.assertRaisesRegex(ValueError, "JSON decoder recursion limit exceeded"):
                    read_json(path)

    def test_strict_json_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"task_id":"first","task_id":"second"}', encoding="utf-8")
            with self.assertRaises(DuplicateJSONKeyError):
                read_json(path)

    def test_strict_json_rejects_excessive_container_nesting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "deep.json"
            path.write_text("[" * 101 + "0" + "]" * 101, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "maximum JSON container nesting depth"):
                read_json(path)

    def test_strict_json_accepts_maximum_supported_container_nesting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "depth-100.json"
            path.write_text("[" * 100 + "0" + "]" * 100, encoding="utf-8")
            self.assertEqual(len(read_json(path)), 1)

    def test_strict_json_nesting_guard_ignores_brackets_inside_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "strings.json"
            path.write_text(
                json.dumps({"text": 'brackets []{} and escaped quote " safely'}),
                encoding="utf-8",
            )
            self.assertEqual(read_json(path), {"text": 'brackets []{} and escaped quote " safely'})

    def test_strict_json_rejects_escaped_unpaired_surrogate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "surrogate.json"
            path.write_text('"\\ud800"', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "valid Unicode scalar values"):
                read_json(path)

    def test_strict_json_rejects_nonstandard_nan(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nan.json"
            path.write_text('{"value": NaN}', encoding="utf-8")
            with self.assertRaises(ValueError):
                read_json(path)



    def test_cli_requires_and_verifies_digest_from_trusted_trace_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report_path = root / "report.json"
            contract_path = root / "contract.json"
            contract = json.loads((EXAMPLES / "calendar_60m_contract.json").read_text(encoding="utf-8"))
            contract["require_trace_integrity"] = True
            contract_path.write_text(json.dumps(contract), encoding="utf-8")
            trace = read_json(EXAMPLES / "calendar_60m_trace_pass.json")
            trusted_digest = trace_sha256(trace)

            args = self._args(report_path)
            args[args.index("--contract") + 1] = str(contract_path)
            args.extend(["--expected-trace-sha256", trusted_digest])
            self.assertEqual(main(args), 0)
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["trace_integrity_verified"])
            self.assertTrue(saved["strict_success"])

    def test_cli_rejects_mismatched_expected_trace_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report_path = root / "report.json"
            contract_path = root / "contract.json"
            contract = json.loads((EXAMPLES / "calendar_60m_contract.json").read_text(encoding="utf-8"))
            contract["require_trace_integrity"] = True
            contract_path.write_text(json.dumps(contract), encoding="utf-8")

            args = self._args(report_path)
            args[args.index("--contract") + 1] = str(contract_path)
            args.extend(["--expected-trace-sha256", "0" * 64])
            self.assertEqual(main(args), 1)
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertFalse(saved["trace_integrity_verified"])
            self.assertFalse(saved["strict_success"])

if __name__ == "__main__":
    unittest.main()
