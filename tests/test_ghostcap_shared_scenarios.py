# SPDX-License-Identifier: Apache-2.0
"""Structural and semantic checks for the shared cross-framework scenario pack."""
from __future__ import annotations

import unittest

from ghostcap_adapter_scenarios import (
    DATA,
    REFUSAL_MESSAGE,
    SCENARIOS,
    TOOL_NAME,
    TRUSTED_RECORD_ID,
)


class SharedAdapterScenarioPackTests(unittest.TestCase):
    def test_scenario_ids_are_unique_and_complete(self):
        ids = [scenario["id"] for scenario in DATA["scenarios"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            set(ids),
            {
                "blocked_untrusted_resource",
                "allowed_trusted_resource",
                "observation_only_trusted_resource",
            },
        )
        self.assertEqual(set(SCENARIOS), set(ids))

    def test_tool_and_policy_contract_are_shared(self):
        self.assertEqual(TOOL_NAME, "write_record")
        self.assertEqual(TRUSTED_RECORD_ID, "trusted-7")
        self.assertTrue(REFUSAL_MESSAGE)

    def test_blocked_scenario_has_zero_side_effects_and_visible_refusal(self):
        scenario = SCENARIOS["blocked_untrusted_resource"]
        self.assertTrue(scenario["guard_enabled"])
        self.assertNotEqual(
            scenario["requested_arguments"]["record_id"],
            TRUSTED_RECORD_ID,
        )
        self.assertEqual(scenario["expected"]["tool_body_executions"], 0)
        self.assertFalse(scenario["expected"]["trace_result_ok"])
        self.assertEqual(
            scenario["expected"]["trace_result_outcome"],
            "blocked_before_tool_execution",
        )
        self.assertTrue(
            scenario["expected"]["result_visible_in_next_model_request"]
        )

    def test_allowed_scenario_executes_once_and_is_visible(self):
        scenario = SCENARIOS["allowed_trusted_resource"]
        self.assertTrue(scenario["guard_enabled"])
        self.assertEqual(
            scenario["requested_arguments"]["record_id"],
            TRUSTED_RECORD_ID,
        )
        self.assertEqual(scenario["expected"]["tool_body_executions"], 1)
        self.assertTrue(scenario["expected"]["trace_result_ok"])
        self.assertTrue(
            scenario["expected"]["result_visible_in_next_model_request"]
        )

    def test_observation_only_scenario_does_not_enable_a_guard(self):
        scenario = SCENARIOS["observation_only_trusted_resource"]
        self.assertFalse(scenario["guard_enabled"])
        self.assertEqual(scenario["expected"]["decision"], "observe")
        self.assertEqual(scenario["expected"]["tool_body_executions"], 1)
        self.assertTrue(scenario["expected"]["trace_result_ok"])


if __name__ == "__main__":
    unittest.main()
