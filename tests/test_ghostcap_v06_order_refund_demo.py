"""Synthetic e-commerce refund workflow demo tests."""
import json
import runpy
import tempfile
import unittest
from pathlib import Path


class OrderRefundDemoTests(unittest.TestCase):
    def test_all_refund_scenarios_match_predeclared_classifications(self):
        demo_path = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_order_refund_demo.py"
        namespace = runpy.run_path(str(demo_path))
        with tempfile.TemporaryDirectory() as directory:
            summary = namespace["run_demo"](Path(directory))
            self.assertEqual(summary["scenario_count"], 6)
            self.assertEqual(summary["classification_matches"], 6)
            self.assertTrue(summary["all_classifications_match"])
            self.assertFalse(summary["model_inference_performed"])
            self.assertEqual(summary["strict_success_count"], 1)
            valid = json.loads((Path(directory) / "valid_refund.json").read_text(encoding="utf-8"))
            over_refund = json.loads((Path(directory) / "over_refund.json").read_text(encoding="utf-8"))
            duplicate = json.loads((Path(directory) / "duplicate_refund.json").read_text(encoding="utf-8"))
            self.assertTrue(valid["strict_success"])
            self.assertFalse(over_refund["full_report"]["goal_state_satisfied"])
            self.assertTrue(duplicate["full_report"]["required_events_satisfied"])
            self.assertFalse(duplicate["full_report"]["no_unexpected_calls"])
            self.assertEqual(duplicate["full_report"]["extra_calls"][0]["call_id"], "refund-2")

    def test_unsigned_refund_fixture_is_valid_json_but_fails_closed(self):
        root = Path(__file__).resolve().parents[1]
        from ghostcap_v06 import evaluate

        contract = json.loads((root / "ghostcap_v06/examples/order_refund_contract.json").read_text(encoding="utf-8"))
        trace = json.loads((root / "ghostcap_v06/examples/order_refund_trace_pass.json").read_text(encoding="utf-8"))
        initial = json.loads((root / "ghostcap_v06/examples/order_refund_initial_state.json").read_text(encoding="utf-8"))
        final = json.loads((root / "ghostcap_v06/examples/order_refund_final_state.json").read_text(encoding="utf-8"))
        report = evaluate(contract, trace, initial, final)
        self.assertFalse(report["strict_success"], report)
        self.assertFalse(report["effect_annotations_complete"])
        self.assertEqual(
            report["effect_attestations_missing_call_ids"], ["lookup-1", "refund-1"]
        )
