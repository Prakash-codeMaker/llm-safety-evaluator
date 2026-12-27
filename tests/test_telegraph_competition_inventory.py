"""Tests for the safe live intent inventory helpers."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from tools.telegraph_competition_inventory import inventory


class TelegraphCompetitionInventoryTests(unittest.TestCase):
    @patch("tools.telegraph_competition_inventory.get_json")
    def test_only_canonical_candidates_are_queried_and_details_are_recorded(self, get_json):
        def fake(url, timeout=12.0):
            if url.endswith("/engine/v1/intents"):
                return {"intents": [
                    {"intent_name": "TASK_EXECUTION_QUALITY_GENERAL", "canonical": True, "class": "judgment", "miner_count": 4},
                    {"intent_name": "CODE_REVIEW_GENERAL", "canonical": True, "class": "judgment", "miner_count": 1},
                ]}
            if url.endswith("/engine/v1/intents/CODE_REVIEW_GENERAL"):
                return {
                    "intent_name": "CODE_REVIEW_GENERAL",
                    "request": {"params": [{"name": "code", "type": "string"}]},
                    "response": {"fields": [{"name": "verdict", "type": "string"}]},
                    "lifecycle": {"state": "active"},
                    "onchain": {"ready": True},
                }
            if url.endswith("/engine/v1/intents/TASK_EXECUTION_QUALITY_GENERAL"):
                return {
                    "intent_name": "TASK_EXECUTION_QUALITY_GENERAL",
                    "request": {"params": [{"name": "task", "type": "string"}, {"name": "result", "type": "string"}]},
                    "response": {"fields": [{"name": "verdict", "type": "string"}]},
                    "lifecycle": {"state": "active"},
                    "onchain": {"ready": True},
                }
            if "intent_id=CODE_REVIEW_GENERAL" in url:
                return {"intent_id": "CODE_REVIEW_GENERAL", "submitters": 2, "eligible_submitters": 1, "min_submitters": 3, "by_state": {"eligible": 5}}
            if "intent_id=TASK_EXECUTION_QUALITY_GENERAL" in url:
                return {"intent_id": "TASK_EXECUTION_QUALITY_GENERAL", "submitters": 28, "eligible_submitters": 23, "min_submitters": 3, "by_state": {"eligible": 1307}}
            raise AssertionError(f"unexpected URL: {url}")

        get_json.side_effect = fake
        report = inventory()
        self.assertTrue(report["available"])
        self.assertEqual(report["canonical_candidates_found"], 2)
        first = report["inventory_sorted_by_lowest_miner_count_then_pool_size"][0]
        self.assertEqual(first["intent_id"], "CODE_REVIEW_GENERAL")
        self.assertEqual(first["eligible_submitters"], 1)
        self.assertEqual(first["request_params"][0]["name"], "code")
        self.assertTrue(first["response_format_available"])
        self.assertTrue(first["onchain_ready"])

    @patch("tools.telegraph_competition_inventory.get_json")
    def test_noncanonical_candidates_are_not_queried_for_details_or_pool_status(self, get_json):
        get_json.return_value = {"intents": []}
        report = inventory()
        self.assertEqual(report["canonical_candidates_found"], 0)
        self.assertTrue(all(not x["status_available"] for x in report["inventory_sorted_by_lowest_miner_count_then_pool_size"]))
        self.assertTrue(all("detail_available" not in x for x in report["inventory_sorted_by_lowest_miner_count_then_pool_size"]))


if __name__ == "__main__":
    unittest.main()
