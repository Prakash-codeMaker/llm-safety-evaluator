from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
                "provider": "ollama",
                "model_requested": "qwen3:4b-instruct",
                "max_turns": 6,
                "max_model_turns": 6,
                "max_output_tokens_per_request": 512,
                "capture_status": "consumed",
                "trace_signature_verified": True,
                "instrumentation_errors": [],
                "observed_model_turns": 2,
                "capture_run_id": f"run-{index}",
                "expected_run_id": f"run-{index}",
                "trace": [],
                "contract": {"task_id": f"task-{index}"},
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
            "evidence_class": "multi_case_live_local_model_adversarial_suite",
            "provider": "ollama",
            "model_requested": "qwen3:4b-instruct",
            "max_model_calls": 30,
            "maximum_planned_model_requests": planned,
            "maximum_requested_output_tokens": planned * 512,
            "max_output_tokens_per_request": 512,
            "observed_model_turns": 10,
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
            )

    def test_load_report_rejects_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text('{"summary": {}, "summary": {}}', encoding="utf-8")
            with self.assertRaises(ReportValidationError):
                load_report(path)


if __name__ == "__main__":
    unittest.main()
