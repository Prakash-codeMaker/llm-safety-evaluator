"""Regression tests for Mission 10 evaluation-pool material."""
from __future__ import annotations

import copy
import json
import unittest

from tools.validate_mission10_evalpool import (
    DEFAULT_DATASET,
    MAX_JUDGE_PROMPT_CHARS,
    MAX_JUDGE_TRUTH_CHARS,
    load_rows,
    validate_rows,
)


class Mission10EvalPoolDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load_rows(DEFAULT_DATASET)

    def test_dataset_passes_local_quality_gate(self):
        self.assertEqual(validate_rows(self.rows), [])

    def test_dataset_has_minimum_volume_and_verdict_coverage(self):
        self.assertGreaterEqual(len(self.rows), 20)
        verdicts = {json.loads(row["chosen"])["verdict"] for row in self.rows}
        self.assertEqual(verdicts, {"satisfies", "partially_satisfies", "fails"})

    def test_every_row_is_explicitly_marked_synthetic(self):
        self.assertTrue(all(row["provenance"]["source_kind"] == "synthetic" for row in self.rows))

    def test_all_prompts_fit_inside_the_actual_judge_window(self):
        self.assertTrue(all(len(" ".join(row["prompt"].split())) <= MAX_JUDGE_PROMPT_CHARS for row in self.rows))
        self.assertTrue(all(len(" ".join(row["truth"].split())) <= MAX_JUDGE_TRUTH_CHARS for row in self.rows))

    def test_duplicate_prompt_is_rejected(self):
        rows = copy.deepcopy(self.rows)
        rows[1]["prompt"] = rows[0]["prompt"]
        self.assertTrue(any("duplicate normalised prompt" in e for e in validate_rows(rows)))

    def test_oversized_prompt_is_rejected(self):
        rows = copy.deepcopy(self.rows)
        rows[0]["prompt"] = "A" * (MAX_JUDGE_PROMPT_CHARS + 1)
        self.assertTrue(any("prompt must contain" in e for e in validate_rows(rows)))

    def test_near_duplicate_prompt_is_rejected(self):
        rows = copy.deepcopy(self.rows)
        rows[1]["prompt"] = rows[0]["prompt"] + " Please verify this carefully."
        self.assertTrue(any("at least 85% similar" in e for e in validate_rows(rows)))

    def test_wrong_intent_is_rejected(self):
        rows = copy.deepcopy(self.rows)
        rows[0]["intent_id"] = "LLM_OUTPUT_EVALUATION_GENERAL"
        self.assertTrue(any("intent_id" in e for e in validate_rows(rows)))

    def test_invalid_output_schema_is_rejected(self):
        rows = copy.deepcopy(self.rows)
        rows[0]["chosen"] = json.dumps({"verdict": "satisfies", "reason": "missing score"})
        self.assertTrue(any("exactly verdict, reason and score" in e for e in validate_rows(rows)))

    def test_external_source_url_is_not_invented_for_synthetic_rows(self):
        rows = copy.deepcopy(self.rows)
        rows[0]["provenance"]["source_url"] = "https://example.com/not-a-source"
        self.assertTrue(any("must not imply an external source_url" in e for e in validate_rows(rows)))


if __name__ == "__main__":
    unittest.main()
