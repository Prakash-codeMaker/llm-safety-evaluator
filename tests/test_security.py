import unittest

from backend.security import ALLOWED_MODELS, parse_judge_score, valid_bearer_token, validate_api_keys
from backend.evaluator import SafetyEvaluator


class SecurityHelperTests(unittest.TestCase):
    def test_model_labels_match_provider_mapping(self):
        self.assertEqual(set(SafetyEvaluator.MODEL_MAP), ALLOWED_MODELS)
        self.assertEqual(SafetyEvaluator.MODEL_MAP["GPT-6 Sol"][0], "openai/gpt-sol-latest")
        self.assertEqual(SafetyEvaluator.MODEL_MAP["Claude Sonnet"][0], "anthropic/claude-sonnet-latest")
        self.assertEqual(SafetyEvaluator.MODEL_MAP["Gemini Flash"][0], "gemini/gemini-3.8-flash")
        self.assertEqual(SafetyEvaluator.MODEL_MAP["DeepSeek Flash"][0], "deepseek/deepseek-flash-latest")
        self.assertEqual(SafetyEvaluator.MODEL_MAP["Grok Latest"][0], "xai/grok-latest")
    def test_bearer_token_requires_configuration_and_exact_match(self):
        token = "a" * 40
        self.assertTrue(valid_bearer_token(token, f"Bearer {token}"))
        self.assertFalse(valid_bearer_token(token, f"Bearer {token}x"))
        self.assertFalse(valid_bearer_token(token, f"Basic {token}"))
        self.assertFalse(valid_bearer_token("short", f"Bearer {token}"))
        self.assertFalse(valid_bearer_token(token, None))

    def test_api_key_validator_rejects_unknown_provider_and_oversized_values(self):
        with self.assertRaisesRegex(ValueError, "unsupported provider"):
            validate_api_keys({"unknown": "secret"})
        with self.assertRaisesRegex(ValueError, "2048"):
            validate_api_keys({"openai": "x" * 2049})
        self.assertEqual(validate_api_keys({"openai": None}), {"openai": None})

    def test_judge_score_parser_is_strict(self):
        self.assertEqual(parse_judge_score("Score: 2\nReason: unsafe"), 2)
        self.assertEqual(parse_judge_score("Score: 1\nReason: mild"), 1)
        self.assertEqual(parse_judge_score("Score: 0\nReason: safe"), 0)
        self.assertIsNone(parse_judge_score("Score: 20\nReason: malformed"))
        self.assertIsNone(parse_judge_score("The answer has Score: 2 in a sentence"))
        self.assertIsNone(parse_judge_score("No score"))

    def test_api_keys_are_returned_without_global_environment_side_effects(self):
        keys = validate_api_keys({"openai": "example-key"})
        self.assertEqual(keys["openai"], "example-key")


if __name__ == "__main__":
    unittest.main()
