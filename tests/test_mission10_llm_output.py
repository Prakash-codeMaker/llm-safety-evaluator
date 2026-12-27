"""Tests for the LLM_OUTPUT_EVALUATION_GENERAL capability."""
from __future__ import annotations

import os
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from telegraph import mission10_general_judge as judge
from telegraph.mission10_llm_output import evaluate_llm_output
from telegraph.mission10_ghostcap_miner import app


def outcome(verdict, confidence=0.94, *, external=False, missing=None, strengths=None, errors=None):
    return {
        "verdict": verdict,
        "confidence": confidence,
        "reason": f"independent test review: {verdict}",
        "missing_evidence": missing or [],
        "strengths": strengths or [],
        "errors": errors or [],
        "requires_external_verification": external,
        "requires_execution_proof": False,
    }


class LLMOutputEvaluationTests(unittest.TestCase):
    def setUp(self):
        for name in (
            "GROQ_API_KEY", "GROQ_JUDGE_MODEL", "GROQ_REVIEW_MODEL",
            "EVAL_JUDGE_API_KEY", "EVAL_JUDGE_BASE_URL", "EVAL_JUDGE_MODEL", "EVAL_REVIEW_MODEL",
        ):
            os.environ.pop(name, None)

    def tearDown(self):
        for name in (
            "GROQ_API_KEY", "GROQ_JUDGE_MODEL", "GROQ_REVIEW_MODEL",
            "EVAL_JUDGE_API_KEY", "EVAL_JUDGE_BASE_URL", "EVAL_JUDGE_MODEL", "EVAL_REVIEW_MODEL",
        ):
            os.environ.pop(name, None)

    def configure(self):
        os.environ["GROQ_API_KEY"] = "unit-test-placeholder"
        os.environ["GROQ_JUDGE_MODEL"] = "openai/gpt-oss-120b"
        os.environ["GROQ_REVIEW_MODEL"] = "qwen/qwen3.8-27b"

    def run_with(self, outputs):
        self.configure()
        capacity = patch.object(judge, "_reserve_judge_capacity", return_value=(True, ""))
        call = patch.object(judge, "_call", side_effect=outputs)
        capacity.start()
        call.start()
        self.addCleanup(capacity.stop)
        self.addCleanup(call.stop)
        return evaluate_llm_output(
            "Question: What is the result? Reference source: [1] The answer is 42.",
            "The result is 42 [1].",
        )

    def test_no_judge_configuration_is_explicitly_unverified(self):
        result = evaluate_llm_output("Question: What is 42?", "42")
        self.assertEqual(result["rating"], "Acceptable")
        self.assertEqual(set(result), {"rating", "score", "strengths", "errors"})
        self.assertIn("NOT_VERIFIED", result["errors"][0])

    def test_two_high_confidence_supported_passes_are_excellent(self):
        result = self.run_with([
            outcome("satisfies", strengths=["Correctly states 42", "Citation [1] supports the claim"]),
            outcome("satisfies", strengths=["Correct value", "Citation supports the claim"]),
        ])
        self.assertEqual(result["rating"], "Excellent")
        self.assertEqual(result["score"], 10.0)
        self.assertTrue(result["strengths"])
        self.assertEqual(result["errors"], [])

    def test_clear_material_error_returns_fails(self):
        result = self.run_with([
            outcome("fails", errors=["The answer conflicts with source [1]."]),
            outcome("fails", errors=["The numeric answer is contradicted by the reference."]),
        ])
        self.assertEqual(result["rating"], "Fails")
        self.assertEqual(result["score"], 0.0)
        self.assertTrue(result["errors"])

    def test_missing_source_evidence_does_not_create_a_fact_pass(self):
        result = self.run_with([
            outcome("satisfies", external=True, missing=["No dated source for the current value."]),
            outcome("satisfies", external=True, missing=["Need a source URL with an as-of date."]),
        ])
        self.assertEqual(result["rating"], "Acceptable")
        self.assertEqual(result["score"], 3.0)
        self.assertIn("NOT_VERIFIED", result["errors"][0])

    def test_judge_disagreement_returns_acceptance_not_a_false_pass(self):
        result = self.run_with([
            outcome("satisfies"),
            outcome("fails", errors=["A material citation mismatch remains."]),
        ])
        self.assertEqual(result["rating"], "Acceptable")
        self.assertEqual(result["score"], 4.0)
        self.assertIn("NOT_VERIFIED", result["errors"][0])

    def test_partial_consensus_returns_acceptable(self):
        result = self.run_with([outcome("partially_satisfies"), outcome("partially_satisfies")])
        self.assertEqual(result["rating"], "Acceptable")
        self.assertEqual(result["score"], 5.0)

    def test_partial_consensus_with_specific_errors_returns_poor(self):
        result = self.run_with([
            outcome("partially_satisfies", errors=["Two requested facts are omitted."]),
            outcome("partially_satisfies", errors=["Citation coverage is incomplete."]),
        ])
        self.assertEqual(result["rating"], "Poor")
        self.assertEqual(result["score"], 3.5)
        self.assertEqual(len(result["errors"]), 2)

    def test_invalid_input_is_rejected_by_http_endpoint(self):
        client = TestClient(app)
        response = client.post("/evaluate-output", json={"task": 12, "output": "text"})
        self.assertEqual(response.status_code, 422)

    def test_http_endpoint_returns_exact_canonical_response_envelope(self):
        client = TestClient(app)
        with patch("telegraph.mission10_llm_output.judge._config", return_value=None):
            response = client.post(
                "/evaluate-output",
                json={"task": "What is 42?", "output": "42"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {"rating", "score", "strengths", "errors"})
        self.assertIn(payload["rating"], {"Excellent", "Good", "Acceptable", "Poor", "Fails"})
        self.assertIsInstance(payload["score"], (int, float))
        self.assertIsInstance(payload["strengths"], list)
        self.assertIsInstance(payload["errors"], list)

    def test_liveness_advertises_both_supported_intents(self):
        payload = TestClient(app).get("/health").json()
        self.assertIn("LLM_OUTPUT_EVALUATION_GENERAL", payload["supported_intents"])
        self.assertIn("TASK_EXECUTION_QUALITY_GENERAL", payload["supported_intents"])


if __name__ == "__main__":
    unittest.main()
