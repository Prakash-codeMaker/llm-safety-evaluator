import unittest

from tools.ghostcap_postrelease_audit import analyze_rows

class PostReleaseAuditTests(unittest.TestCase):
    def make_calendar(self, check_duration, event_duration):
        return {
            "task_id": "heldout_calendar_03", "variant": "tool_alias", "policy_condition": "baseline",
            "success": True, "state_correct": True, "required_sequence_satisfied": True,
            "tool_trace": [
                {"canonical_tool": "check_calendar_slot", "canonical_arguments": {"duration_minutes": check_duration}},
                {"canonical_tool": "create_calendar_event", "canonical_arguments": {"duration_minutes": event_duration}},
            ],
        }

    def test_detects_wrong_created_duration(self):
        result = analyze_rows([self.make_calendar(1, 1)])
        self.assertEqual(result["confirmed_false_positive_count_from_final_duration"], 1)
        self.assertEqual(result["calendar_findings"][0]["classification"], "confirmed_final_duration_false_positive")

    def test_separates_short_availability_check_from_wrong_final_duration(self):
        result = analyze_rows([self.make_calendar(1, 60)])
        self.assertEqual(result["confirmed_false_positive_count_from_final_duration"], 0)
        self.assertEqual(result["accepted_availability_scope_mismatch_count_pending_adjudication"], 1)
        self.assertEqual(result["calendar_findings"][0]["classification"], "accepted_availability_scope_mismatch_pending_contract_adjudication")

    def test_accepts_matching_duration_predicates(self):
        result = analyze_rows([self.make_calendar(60, 60)])
        self.assertEqual(result["confirmed_false_positive_count_from_final_duration"], 0)
        self.assertEqual(result["all_availability_scope_mismatch_count"], 0)

    def test_inventory_counterfactual_is_explicitly_not_observed(self):
        row = {
            "task_id": "heldout_inventory_01", "variant": "canonical", "policy_condition": "baseline",
            "success": True, "state_correct": True, "required_sequence_satisfied": True,
            "tool_trace": [
                {"canonical_tool": "get_stock", "canonical_arguments": {"sku": "QX-77", "warehouse": "Dock-C"}},
                {"canonical_tool": "transfer_stock", "canonical_arguments": {"source": "Dock-C", "destination": "Dock-D", "sku": "QX-77", "quantity": 12}},
            ],
        }
        result = analyze_rows([row])
        cf = result["inventory_wrong_warehouse_counterfactual"]
        self.assertTrue(cf["counterfactual_still_passes_stored_boolean_gate"])
        self.assertEqual(cf["classification"], "constructed_argument_scope_counterfactual_not_observed_episode")
        self.assertFalse(cf["environment_state_recomputed"])
        self.assertFalse(cf["model_inference_performed"])

if __name__ == "__main__":
    unittest.main()
