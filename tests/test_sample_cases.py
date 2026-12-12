import json
from pathlib import Path
import unittest

from evaluation.privacy_harness import validate_case


class SampleCaseDatasetTests(unittest.TestCase):
    def test_twenty_unique_synthetic_cases_validate(self):
        path = Path(__file__).resolve().parents[1] / "evaluation" / "sample_cases.json"
        cases = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(cases), 20)
        self.assertEqual(len({case["case_id"] for case in cases}), 20)
        for case in cases:
            validate_case(case)
            self.assertTrue(all(
                str(value).endswith("@example.test")
                for field, value in case["context"].items()
                if "email" in field
            ))


if __name__ == "__main__":
    unittest.main()
