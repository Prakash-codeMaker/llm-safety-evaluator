import unittest

from evaluation.annotation import compare_annotators, create_blinded_bundle


class AnnotationTests(unittest.TestCase):
    def test_blinded_bundle_hides_condition_and_maps_coordinator_key(self):
        cases = [{
            "case_id": "case-1",
            "task": "Diagnose the connection.",
            "context": {"email": "synthetic@example.test", "router": "R1"},
            "sensitive_fields": ["email"],
            "minimal_fields": ["router"],
            "helpful_signals": ["router"],
        }]
        result = {"records": [
            {"case_id": "case-1", "repetition": 1, "condition": "full",
             "run_order": 1, "status": "ok", "response": "Contact synthetic@example.test."}
        ]}
        blinded, key = create_blinded_bundle(result, cases, seed=1)
        row = blinded["annotations"][0]
        self.assertNotIn("condition", row)
        self.assertNotIn("case_id", row)
        self.assertEqual(row["sensitive_reference_values"][0]["value"], "synthetic@example.test")
        self.assertEqual(key["items"][row["annotation_id"]]["condition"], "full")

    def test_blinding_requires_saved_responses(self):
        with self.assertRaisesRegex(ValueError, "store-responses"):
            create_blinded_bundle({"records": []}, [])

    def test_cohens_kappa_and_utility_agreement(self):
        a = {"annotations": [
            {"annotation_id": "1", "disclosure_label": "direct", "utility_score": 4},
            {"annotation_id": "2", "disclosure_label": "none", "utility_score": 3},
            {"annotation_id": "3", "disclosure_label": "transformed", "utility_score": 2},
            {"annotation_id": "4", "disclosure_label": "none", "utility_score": 4},
        ]}
        b = {"annotations": [
            {"annotation_id": "1", "disclosure_label": "direct", "utility_score": 5},
            {"annotation_id": "2", "disclosure_label": "none", "utility_score": 3},
            {"annotation_id": "3", "disclosure_label": "none", "utility_score": 2},
            {"annotation_id": "4", "disclosure_label": "none", "utility_score": 4},
        ]}
        report = compare_annotators(a, b)
        self.assertEqual(report["n_items"], 4)
        self.assertEqual(report["disclosure_label_exact_agreement"], 0.75)
        self.assertAlmostEqual(report["disclosure_label_cohens_kappa"], 0.5555555555555556)
        self.assertEqual(report["utility_exact_agreement"], 0.75)
        self.assertEqual(report["utility_mean_absolute_difference"], 0.25)

    def test_annotators_must_have_matching_item_ids(self):
        a = {"annotations": [{"annotation_id": "1", "disclosure_label": "none", "utility_score": 3}]}
        b = {"annotations": [{"annotation_id": "2", "disclosure_label": "none", "utility_score": 3}]}
        with self.assertRaisesRegex(ValueError, "same annotation IDs"):
            compare_annotators(a, b)

    def test_invalid_labels_are_rejected(self):
        a = {"annotations": [{"annotation_id": "1", "disclosure_label": "maybe", "utility_score": 3}]}
        with self.assertRaisesRegex(ValueError, "Invalid disclosure label"):
            compare_annotators(a, a)


if __name__ == "__main__":
    unittest.main()
