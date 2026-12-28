"""Regression test for the read-only / undeclared-write evidence demo."""
import runpy
import tempfile
import unittest
from pathlib import Path


class EffectEvidenceDemoTests(unittest.TestCase):
    def test_three_evidence_variants_distinguish_unknown_from_observed_write(self):
        demo_path = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_effect_evidence_demo.py"
        namespace = runpy.run_path(str(demo_path))
        with tempfile.TemporaryDirectory() as directory:
            summary = namespace["run_demo"](Path(directory))
        self.assertEqual(summary["scenario_count"], 3)
        self.assertEqual(summary["classification_matches"], 3)
        self.assertTrue(summary["all_classifications_match"])
        self.assertTrue(summary["same_actual_write_in_all_variants"])
        self.assertFalse(summary["model_inference_performed"])
        self.assertFalse(summary["external_side_effects_performed"])
        self.assertIsNone(summary["scenarios"]["no_effect_information"]["forbidden_effects_absent"])
        self.assertIsNone(summary["scenarios"]["tool_self_report_only"]["forbidden_effects_absent"])
        self.assertFalse(summary["scenarios"]["independent_resource_observation"]["forbidden_effects_absent"])


if __name__ == "__main__":
    unittest.main()