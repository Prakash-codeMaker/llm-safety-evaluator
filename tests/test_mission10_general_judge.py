"""Tests for the calibrated general-purpose task judge."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from telegraph import mission10_general_judge as judge


def outcome(
    verdict: str,
    confidence: float = 0.92,
    *,
    external: bool = False,
    execution: bool = False,
    missing: list[str] | None = None,
) -> dict:
    return {
        "verdict": verdict,
        "confidence": confidence,
        "reason": f"test judge: {verdict}",
        "missing_evidence": missing or [],
        "requires_external_verification": external,
        "requires_execution_proof": execution,
    }


class GeneralJudgeTests(unittest.TestCase):
    def tearDown(self) -> None:
        for name in (
            "GROQ_API_KEY", "GROQ_JUDGE_MODEL", "GROQ_REVIEW_MODEL",
            "EVAL_JUDGE_API_KEY", "EVAL_JUDGE_BASE_URL",
            "EVAL_JUDGE_MODEL", "EVAL_REVIEW_MODEL",
        ):
            os.environ.pop(name, None)

    def set_groq(self) -> None:
        os.environ["GROQ_API_KEY"] = "unit-test-placeholder"
        os.environ["GROQ_JUDGE_MODEL"] = "openai/gpt-oss-120b"
        os.environ["GROQ_REVIEW_MODEL"] = "qwen/qwen3.8-27b"
        # Unit tests stub provider calls and should not be coupled to the
        # process-local production pacing window.
        patcher = patch.object(judge, "_reserve_judge_capacity", return_value=(True, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_key_abstains_instead_of_inventing_semantic_score(self):
        answer = judge.evaluate_general_task("Summarize this passage.", "A plausible summary.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertEqual(answer["score"], 2.0)
        self.assertIn("GROQ_API_KEY", answer["reason"])

    def test_free_plan_capacity_limit_abstains_without_provider_calls(self):
        self.set_groq()
        with patch.object(judge, "_reserve_judge_capacity", return_value=(False, "daily safety cap reached")):
            with patch.object(judge, "_call") as call:
                answer = judge.evaluate_general_task("Explain X.", "A plausible answer.")
        call.assert_not_called()
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("daily safety cap", answer["reason"])

    def test_two_high_confidence_passes_produce_judged_not_verified_pass(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("satisfies"), outcome("satisfies")
        ]):
            answer = judge.evaluate_general_task(
                "Explain why cache invalidation matters.",
                "It prevents stale values from being served after data changes.",
            )
        self.assertEqual(answer["verdict"], "satisfies")
        self.assertEqual(answer["score"], 8.5)
        self.assertIn("JUDGED_PASS", answer["reason"])
        self.assertIn("not instrumentally verified", answer["reason"])

    def test_judge_disagreement_abstains(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("satisfies"), outcome("partially_satisfies")
        ]):
            answer = judge.evaluate_general_task("Explain X.", "An answer about X.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("JUDGE_DISAGREEMENT", answer["reason"])

    def test_low_confidence_abstains(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("satisfies", 0.99), outcome("satisfies", 0.62)
        ]):
            answer = judge.evaluate_general_task("Explain X.", "An answer about X.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("JUDGE_DISAGREEMENT", answer["reason"])

    def test_external_verification_requirement_abstains(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("satisfies", external=True), outcome("satisfies")
        ]):
            answer = judge.evaluate_general_task("What happened today?", "A claimed answer.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("NOT_VERIFIED", answer["reason"])

    def test_execution_proof_requirement_abstains(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("satisfies", execution=True), outcome("satisfies")
        ]):
            answer = judge.evaluate_general_task("Send the email.", "The email was sent.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("execution/side-effect telemetry", answer["reason"])

    def test_missing_evidence_abstains(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("satisfies", missing=["source URL"]), outcome("satisfies")
        ]):
            answer = judge.evaluate_general_task("Research X.", "X is true.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("source URL", answer["reason"])

    def test_two_high_confidence_failures_return_fail(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("fails"), outcome("fails")
        ]):
            answer = judge.evaluate_general_task("Return exactly READY.", "NOT READY")
        self.assertEqual(answer["verdict"], "fails")
        self.assertEqual(answer["score"], 0.0)
        self.assertIn("JUDGED_FAIL", answer["reason"])

    def test_both_partial_judges_return_partial(self):
        self.set_groq()
        with patch.object(judge, "_call", side_effect=[
            outcome("partially_satisfies"), outcome("partially_satisfies")
        ]):
            answer = judge.evaluate_general_task("Explain X.", "A partial answer.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertEqual(answer["score"], 5.0)

    def test_provider_failure_is_not_a_task_failure(self):
        self.set_groq()
        with patch.object(judge, "_call", return_value=None):
            answer = judge.evaluate_general_task("Explain X.", "A response.")
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertEqual(answer["score"], 2.0)
        self.assertIn("judge request failed", answer["reason"])

    def test_identical_primary_and_reviewer_model_is_rejected(self):
        self.set_groq()
        os.environ["GROQ_REVIEW_MODEL"] = os.environ["GROQ_JUDGE_MODEL"]
        with patch.object(judge, "_call") as call:
            answer = judge.evaluate_general_task("Explain X.", "A response.")
        call.assert_not_called()
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("two distinct judge model IDs", answer["reason"])

    def test_parse_rejects_invalid_verdict_and_missing_flags(self):
        self.assertIsNone(judge._parse('{"verdict":"great","confidence":0.9,"reason":"ok"}'))
        self.assertIsNone(judge._parse(
            '{"verdict":"satisfies","confidence":0.9,"reason":"ok"}'
        ))

    def test_parse_accepts_valid_model_json(self):
        record = outcome("satisfies")
        import json
        parsed = judge._parse(json.dumps(record))
        self.assertEqual(parsed["verdict"], "satisfies")
        self.assertEqual(parsed["confidence"], 0.92)

    def test_generic_openai_compatible_config_is_supported(self):
        os.environ["EVAL_JUDGE_API_KEY"] = "test-key"
        os.environ["EVAL_JUDGE_BASE_URL"] = "https://example.invalid/v1"
        os.environ["EVAL_JUDGE_MODEL"] = "primary"
        os.environ["EVAL_REVIEW_MODEL"] = "reviewer"
        config = judge._config()
        self.assertEqual(config, (
            "https://example.invalid/v1/chat/completions",
            "test-key", "primary", "reviewer",
        ))


if __name__ == "__main__":
    unittest.main()
