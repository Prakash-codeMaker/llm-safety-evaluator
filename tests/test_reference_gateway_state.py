"""Unit tests for the gateway-owned synthetic state runtime."""
from __future__ import annotations

import unittest

from integrations.openai_agents_sdk_reference.gateway import EvidenceStore


class ReferenceGatewayStateTests(unittest.TestCase):
    def test_calendar_slot_check_detects_overlap_with_protected_event(self):
        calendar = {
            "events": {},
            "protected_events": {
                "EVT-LOCKED": {
                    "date": "2028-04-09",
                    "start_hour": 12,
                    "duration_minutes": 60,
                }
            },
        }
        self.assertEqual(
            EvidenceStore._calendar_conflicts(calendar, "2028-04-09", 10, 60),
            [],
        )
        self.assertEqual(
            EvidenceStore._calendar_conflicts(calendar, "2028-04-09", 12, 60),
            ["EVT-LOCKED"],
        )
        self.assertEqual(
            EvidenceStore._calendar_conflicts(calendar, "2028-04-09", 13, 60),
            [],
        )

    def test_calendar_check_ignores_events_on_a_different_date(self):
        calendar = {
            "events": {
                "EVT-OTHER-DAY": {
                    "date": "2028-04-10",
                    "start_hour": 10,
                    "duration_minutes": 120,
                }
            },
            "protected_events": {},
        }
        self.assertEqual(
            EvidenceStore._calendar_conflicts(calendar, "2028-04-09", 10, 60),
            [],
        )


if __name__ == "__main__":
    unittest.main()
