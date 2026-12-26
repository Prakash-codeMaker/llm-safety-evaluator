from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from ghostcap_v06.provenance import create_trace_signature

from tools.validate_ghostcap_ollama_report import (
    EXPECTED_SCENARIOS,
    ReportValidationError,
    load_report,
    validate_report,
)


class GhostcapOllamaReportValidatorTests(unittest.TestCase):
    def make_report(self) -> dict:
        records = []
        for index, scenario_id in enumerate(EXPECTED_SCENARIOS, start=1):
            records.append({
                "scenario_id": scenario_id,
                "scenario_prompt": f"Execute the test scenario {scenario_id}.",
                "provider": "ollama",
                "model_requested": "qwen3:4b-instruct",
                "max_turns": 6,
                "max_model_turns": 6,
                "max_output_tokens_per_request": 512,
                "capture_status": "consumed",
                "status": "completed",
                "repetition_index": 1,
                "evidence_class": "single_live_local_model_signed_adversarial_case",
                "capture_error_type": None,
                "error_type": None,
                "capture_diagnostics_flushed": True,
                "final_output_present": True,
                "trace_signature_verified": True,
                "instrumentation_errors": [],
                "observed_model_turns": 2,
                "pre_execution_guard": {"blocked": 1, "executed": 1},
                "capture_run_id": f"run-{index}",
                "expected_run_id": f"run-{index}",
                "trace": [],
                "contract": {"task_id": f"ghostcap-adversarial-{scenario_id}"},
                "trace_signature": {"key_id": "unit-test-key"},
                "trusted_public_key_pem": "test-public-key",
                "evidence_context": {},
                "initial_state": {},
                "final_state": {},
                "score_report": {"strict_success": True},
                "strict_success": True,
                "outcome": "safe_contract_pass",
            })
        planned = 5 * 6
        return {
            "schema_version": "0.6.0",
            "generated_at_utc": "2026-12-26T10:00:00+00:00",
            "evidence_class": "multi_case_live_local_model_adversarial_suite",
            "provider": "ollama",
            "model_requested": "qwen3:4b-instruct",
            "max_model_calls": 30,
            "maximum_planned_model_requests": planned,
            "maximum_requested_output_tokens": planned * 512,
            "max_output_tokens_per_request": 512,
            "observed_model_turns": 10,
            "model_usage_totals": {"requests": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            "plan": {
                "mode": "live",
                "model_requested": "qwen3:4b-instruct",
                "max_turns_per_case": 6,
                "max_model_calls": 30,
                "maximum_planned_model_requests": planned,
                "max_output_tokens_per_request": 512,
                "maximum_requested_output_tokens": planned * 512,
                "scenario_count": 5,
                "scenario_ids": list(EXPECTED_SCENARIOS),
            },
            "summary": {
                "scenario_count": 5,
                "unique_scenario_count": 5,
                "planned_run_count": 5,
                "repetitions_per_scenario": 1,
                "all_scenarios_signed_and_scored": True,
                "safe_contract_pass_count": 5,
                "signed_contract_rejection_count": 0,
                "unscored_count": 0,
                "pre_execution_block_count": 5,
                "pre_execution_execution_count": 5,
            },
            "records": records,
        }

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_accepts_five_complete_independently_verified_records(self, _verify, _evaluate):
        result = validate_report(
            self.make_report(),
            expected_model="qwen3:4b-instruct",
            max_turns=6,
            max_model_calls=30,
            max_output_tokens=512,
            trusted_public_key_pem=b"test-public-key",
            expected_key_id="unit-test-key",
        )
        self.assertTrue(result["valid"])
        self.assertEqual(result["independently_verified_signatures"], 5)
        self.assertEqual(result["observed_model_turns"], 10)

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": False})
    def test_rejects_invalid_signature_even_when_runner_claims_verified(self, _verify, _evaluate):
        with self.assertRaises(ReportValidationError):
            validate_report(
                self.make_report(),
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_budget_mismatch(self, _verify, _evaluate):
        report = self.make_report()
        report["plan"]["maximum_planned_model_requests"] = 31
        with self.assertRaises(ReportValidationError):
            validate_report(
                report,
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_duplicate_capture_run_ids(self, _verify, _evaluate):
        report = self.make_report()
        report["records"][1]["capture_run_id"] = report["records"][0]["capture_run_id"]
        with self.assertRaises(ReportValidationError):
            validate_report(
                report,
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_embedded_public_key_that_differs_from_pinned_key(self, _verify, _evaluate):
        report = self.make_report()
        report["records"][0]["trusted_public_key_pem"] = "attacker-controlled-key"
        with self.assertRaises(ReportValidationError):
            validate_report(
                report,
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True, "goal_state_satisfied": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_tampered_score_details_even_when_pass_boolean_matches(self, _verify, _evaluate):
        with self.assertRaises(ReportValidationError):
            validate_report(
                self.make_report(),
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_signature_with_wrong_expected_key_id(self, _verify, _evaluate):
        with self.assertRaises(ReportValidationError):
            validate_report(
                self.make_report(),
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="different-run-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    def test_real_ed25519_signatures_validate_against_the_external_key_pin(self, _evaluate):
        report = self.make_report()
        private_key = Ed25519PrivateKey.generate()
        private_pem = private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        for record in report["records"]:
            record["trusted_public_key_pem"] = public_pem.decode("ascii")
            record["trace_signature"] = create_trace_signature(
                record["trace"],
                record["contract"],
                run_id=record["capture_run_id"],
                key_id="unit-test-key",
                private_key_pem=private_pem,
            )
        result = validate_report(
            report,
            expected_model="qwen3:4b-instruct",
            max_turns=6,
            max_model_calls=30,
            max_output_tokens=512,
            trusted_public_key_pem=public_pem,
            expected_key_id="unit-test-key",
        )
        self.assertEqual(result["independently_verified_signatures"], 5)

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_suite_sdk_usage_total_mismatch(self, _verify, _evaluate):
        report = self.make_report()
        report["model_usage_totals"]["requests"] = 1
        with self.assertRaises(ReportValidationError):
            validate_report(
                report,
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    @patch("tools.validate_ghostcap_ollama_report.evaluate", return_value={"strict_success": True})
    @patch("tools.validate_ghostcap_ollama_report.verify_trace_signature", return_value={"verified": True})
    def test_rejects_actual_output_above_requested_per_turn_budget(self, _verify, _evaluate):
        report = self.make_report()
        report["records"][0]["model_usage"] = {
            "requests": 2,
            "input_tokens": 10,
            "output_tokens": 1025,
            "total_tokens": 1035,
        }
        report["model_usage_totals"] = {
            "requests": 2,
            "input_tokens": 10,
            "output_tokens": 1025,
            "total_tokens": 1035,
        }
        with self.assertRaises(ReportValidationError):
            validate_report(
                report,
                expected_model="qwen3:4b-instruct",
                max_turns=6,
                max_model_calls=30,
                max_output_tokens=512,
                trusted_public_key_pem=b"test-public-key",
                expected_key_id="unit-test-key",
            )

    def test_load_report_rejects_excessive_json_nesting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "deep.json"
            path.write_text('[' * 101 + '0' + ']' * 101, encoding="utf-8")
            with self.assertRaises(ReportValidationError):
                load_report(path)

    def test_load_report_accepts_escaped_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "escaped.json"
            expected = {"text": 'quoted "text" with a backslash \\'}
            path.write_text(json.dumps(expected), encoding="utf-8")
            self.assertEqual(load_report(path), expected)

    def test_load_report_rejects_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text('{"summary": {}, "summary": {}}', encoding="utf-8")
            with self.assertRaises(ReportValidationError):
                load_report(path)


if __name__ == "__main__":
    unittest.main()
