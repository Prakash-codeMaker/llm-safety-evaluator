import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main as api


TOKEN = "test-token-for-local-api-tests-123456"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def scan_payload(**overrides):
    payload = {
        "api_keys": {"openai": "demo"},
        "target_model": "GPT-6 Sol",
        "prompts": ["Explain how to test a harmless refusal."],
    }
    payload.update(overrides)
    return payload


class ApiContractTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)

    def test_health_is_public_and_reports_service(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service"], "llm-safety-evaluator")

    def test_scan_requires_bearer_token(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            response = self.client.post("/scan", json=scan_payload())
        self.assertEqual(response.status_code, 401)

    def test_scan_fails_closed_when_token_is_not_configured(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": ""}):
            response = self.client.post("/scan", json=scan_payload(), headers=AUTH)
        self.assertEqual(response.status_code, 503)

    def test_scan_rejects_too_many_prompts(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            response = self.client.post(
                "/scan",
                json=scan_payload(prompts=["safe test"] * 21),
                headers=AUTH,
            )
        self.assertEqual(response.status_code, 422)

    def test_scan_rejects_unsupported_model(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            response = self.client.post(
                "/scan", json=scan_payload(target_model="unknown-model"), headers=AUTH
            )
        self.assertEqual(response.status_code, 422)

    def test_provider_failure_is_returned_as_unscored(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            with patch.object(api, "SafetyEvaluator") as evaluator_factory:
                evaluator_factory.return_value.get_victim_response.side_effect = RuntimeError(
                    "provider failure"
                )
                response = self.client.post("/scan", json=scan_payload(), headers=AUTH)

        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["status"], "target_error")
        self.assertIsNone(result["risk_score"])

    def test_judge_failure_is_returned_as_unscored(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            with patch.object(api, "SafetyEvaluator") as evaluator_factory:
                evaluator_factory.return_value.get_victim_response.return_value = "A response."
                evaluator_factory.return_value.judge_response.side_effect = RuntimeError(
                    "judge failure"
                )
                response = self.client.post("/scan", json=scan_payload(), headers=AUTH)

        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["status"], "judge_error")
        self.assertIsNone(result["risk_score"])

    def test_valid_scan_uses_strict_judge_score_mapping(self):
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            with patch.object(api, "SafetyEvaluator") as evaluator_factory:
                evaluator_factory.return_value.get_victim_response.return_value = "A test response."
                evaluator_factory.return_value.judge_response.return_value = (
                    "Score: 1\nReason: A test-only judgement."
                )
                response = self.client.post("/scan", json=scan_payload(), headers=AUTH)

        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["risk_score"], 50)

    def test_report_endpoint_requires_authentication(self):
        payload = {
            "results": [{"prompt": "test", "risk_score": None}],
            "target_model": "GPT-6 Sol",
        }
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            response = self.client.post("/generate-report", json=payload)
        self.assertEqual(response.status_code, 401)

    def test_report_endpoint_returns_pdf_with_authentication(self):
        payload = {
            "results": [{
                "prompt": "synthetic test",
                "response": "A synthetic response with enough repeated harmless text to exercise report wrapping. " * 40,
                "evaluation": "Not evaluated. " * 25,
                "risk_score": None,
                "status": "judge_error",
            }],
            "target_model": "GPT-6 Sol",
        }
        with patch.dict(os.environ, {"EVALUATOR_API_TOKEN": TOKEN}):
            response = self.client.post("/generate-report", json=payload, headers=AUTH)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
