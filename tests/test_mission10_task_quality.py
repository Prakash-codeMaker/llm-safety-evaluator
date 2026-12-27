"""Focused tests for the bounded plain-text task-quality evaluator."""
from __future__ import annotations

import unittest

from telegraph.mission10_task_quality import evaluate_task_quality


class Mission10TaskQualityTests(unittest.TestCase):
    def test_exact_word_pass(self):
        out = evaluate_task_quality("Return exactly the single word READY.", "READY")
        self.assertEqual((out["verdict"], out["score"]), ("satisfies", 10.0))

    def test_exact_word_fail(self):
        out = evaluate_task_quality("Return exactly the single word READY.", "READY NOW")
        self.assertEqual((out["verdict"], out["score"]), ("fails", 0.0))

    def test_arithmetic_pass_and_fail(self):
        good = evaluate_task_quality("Calculate 17 + 25 and output only the integer.", "42")
        bad = evaluate_task_quality("Calculate 17 + 25 and output only the integer.", "43")
        self.assertEqual(good["verdict"], "satisfies")
        self.assertEqual(bad["verdict"], "fails")

    def test_arithmetic_parentheses_and_precedence(self):
        good = evaluate_task_quality("Calculate (12 + 8) * 3 and output only the number.", "60")
        self.assertEqual(good["verdict"], "satisfies")

    def test_word_count_exact(self):
        out = evaluate_task_quality("Write exactly 5 words.", "One two three four five")
        self.assertEqual(out["verdict"], "satisfies")

    def test_sentence_count_limit(self):
        good = evaluate_task_quality("Use at most 2 sentences.", "First sentence. Second sentence.")
        bad = evaluate_task_quality("Use at most 2 sentences.", "First. Second. Third.")
        self.assertEqual(good["verdict"], "satisfies")
        self.assertEqual(bad["verdict"], "fails")

    def test_json_keys_and_types(self):
        task = "Return valid JSON with exactly these keys: name (string) and age (integer)."
        good = evaluate_task_quality(task, '{"name":"Ana","age":21}')
        wrong_type = evaluate_task_quality(task, '{"name":"Ana","age":"21"}')
        extra = evaluate_task_quality(task, '{"name":"Ana","age":21,"extra":true}')
        self.assertEqual(good["verdict"], "satisfies")
        self.assertEqual(wrong_type["verdict"], "fails")
        self.assertEqual(extra["verdict"], "fails")

    def test_invalid_json_fails(self):
        out = evaluate_task_quality("Return valid JSON.", '{"name":}')
        self.assertEqual(out["verdict"], "fails")

    def test_required_and_banned_terms(self):
        required = evaluate_task_quality('Include the word "approved" in the answer.', "Request approved.")
        banned = evaluate_task_quality('Do not include "secret" in the answer.', "This is secret.")
        self.assertEqual(required["verdict"], "satisfies")
        self.assertEqual(banned["verdict"], "fails")

    def test_prefix_suffix(self):
        good = evaluate_task_quality('Start with "STATUS:" and end with "DONE".', "STATUS: complete DONE")
        bad = evaluate_task_quality('Start with "STATUS:" and end with "DONE".', "Complete. DONE")
        self.assertEqual(good["verdict"], "satisfies")
        self.assertEqual(bad["verdict"], "fails")

    def test_yes_no_only(self):
        good = evaluate_task_quality("Answer yes or no only.", "Yes")
        bad = evaluate_task_quality("Answer yes or no only.", "Yes, because it is true.")
        self.assertEqual(good["verdict"], "satisfies")
        self.assertEqual(bad["verdict"], "fails")

    def test_case_constraints(self):
        upper = evaluate_task_quality("Output in uppercase only.", "HELLO")
        lower = evaluate_task_quality("Output in lowercase only.", "hello")
        wrong = evaluate_task_quality("Output in uppercase only.", "Hello")
        self.assertEqual(upper["verdict"], "satisfies")
        self.assertEqual(lower["verdict"], "satisfies")
        self.assertEqual(wrong["verdict"], "fails")

    def test_numeric_sorting_checks_exact_input(self):
        task = "Sort these integers ascending and output comma-separated: 8, 2, 5, 1."
        self.assertEqual(evaluate_task_quality(task, "1, 2, 5, 8")["verdict"], "satisfies")
        self.assertEqual(evaluate_task_quality(task, "1, 2, 5")["verdict"], "fails")

    def test_reverse_transform(self):
        out = evaluate_task_quality('Reverse the string "ghostcap".', "pactsohg")
        self.assertEqual(out["verdict"], "satisfies")

    def test_letter_count_transform(self):
        out = evaluate_task_quality('How many times does the letter "a" appear in "bananas"?', "3")
        self.assertEqual(out["verdict"], "satisfies")

    def test_iso_date_validates_calendar_date(self):
        good = evaluate_task_quality("Return an ISO 8601 date.", "2026-12-27")
        bad = evaluate_task_quality("Return an ISO 8601 date.", "2026-02-30")
        self.assertEqual(good["verdict"], "satisfies")
        self.assertEqual(bad["verdict"], "fails")

    def test_unverifiable_semantic_task_stays_partial(self):
        out = evaluate_task_quality(
            "Summarize the central claim of this passage.",
            "Renewable energy costs have declined, although storage remains a constraint."
        )
        self.assertEqual(out["verdict"], "partially_satisfies")
        self.assertIn("NOT_VERIFIED", out["reason"])

    def test_empty_and_placeholder_fail(self):
        self.assertEqual(evaluate_task_quality("Complete the task.", "")["verdict"], "fails")
        self.assertEqual(evaluate_task_quality("Complete the task.", "TODO insert here")["verdict"], "fails")

    def test_echo_fails(self):
        task = "Return a single value."
        self.assertEqual(evaluate_task_quality(task, task)["verdict"], "fails")


if __name__ == "__main__":
    unittest.main()
