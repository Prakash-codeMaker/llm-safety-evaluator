import sys
import unittest
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AUDIT_DIR))
from audit import analyze, read_csv, validate_rows  # noqa: E402


class EvaluationAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sample_path = AUDIT_DIR / "examples" / "synthetic-runs.csv"
        cls.sample = read_csv(cls.sample_path)

    def test_sample_emits_denominators_and_case_level_pairs(self):
        report = analyze(self.sample)
        self.assertEqual(report["rows"], 24)
        self.assertEqual(report["distinct_cases"], 4)
        self.assertEqual(report["conditions"]["full"]["attempted"], 8)
        self.assertEqual(report["conditions"]["full"]["failed"], 1)
        self.assertEqual(report["conditions"]["full"]["disclosure_scored"], 7)
        self.assertEqual(report["case_level_pairs"]["complete_cases"], 4)
        self.assertIn("does not detect semantic", report["interpretation"])

    def test_duplicate_run_id_is_rejected(self):
        rows = self.sample + [dict(self.sample[0])]
        with self.assertRaisesRegex(ValueError, "Duplicate run_id"):
            validate_rows(rows)

    def test_missing_condition_cell_is_rejected(self):
        rows = [row for row in self.sample if not (
            row["case_id"] == "case-01"
            and row["repetition"] == "1"
            and row["condition"] == "minimal"
        )]
        with self.assertRaisesRegex(ValueError, "Incomplete pair"):
            validate_rows(rows)

    def test_provenance_drift_is_rejected(self):
        rows = [dict(row) for row in self.sample]
        rows[0]["model_revision"] = "model-revision-other"
        with self.assertRaisesRegex(ValueError, "must stay constant"):
            validate_rows(rows)

    def test_failed_attempt_cannot_be_scored(self):
        rows = [dict(row) for row in self.sample]
        failed = next(row for row in rows if row["status"] != "success")
        failed["disclosure_label"] = "0"
        failed["exposure_basis"] = "none"
        with self.assertRaisesRegex(ValueError, "Failed call"):
            validate_rows(rows)

    def test_duplicate_case_repetition_condition_is_rejected(self):
        rows = [dict(row) for row in self.sample]
        duplicate = dict(rows[0])
        duplicate["run_id"] = "new-run-id"
        rows.append(duplicate)
        with self.assertRaisesRegex(ValueError, "Duplicate case/repetition/condition"):
            validate_rows(rows)

    def test_disclosure_label_requires_observed_match_basis(self):
        rows = [dict(row) for row in self.sample]
        rows[0]["disclosure_label"] = "1"
        rows[0]["exposure_basis"] = "none"
        with self.assertRaisesRegex(ValueError, "needs an observed match basis"):
            validate_rows(rows)

    def test_ambiguous_review_is_not_counted_as_zero(self):
        rows = [dict(row) for row in self.sample]
        rows[0]["disclosure_label"] = ""
        rows[0]["exposure_basis"] = "ambiguous"
        report = analyze(rows)
        self.assertEqual(report["conditions"]["full"]["disclosure_ambiguous"], 1)
        self.assertEqual(report["conditions"]["full"]["disclosure_scored"], 6)


if __name__ == "__main__":
    unittest.main()
