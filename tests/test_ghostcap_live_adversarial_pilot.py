"""Canonical scorer audit of successful traces from live Groq pilot 003.

The fixtures below are the two fully completed live-model traces. They are
small, synthetic, and in-memory; they are not independent benchmark samples.
"""
from __future__ import annotations

import copy
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ABLATION = runpy.run_path(str(ROOT / "tools" / "run_ghostcap_v06_multifamily_ablation.py"))
FAMILIES = ABLATION["FAMILIES"]
action_contract = ABLATION["action_contract"]
build_family = ABLATION["build_family"]
evaluate = __import__("ghostcap_v06", fromlist=["evaluate"]).evaluate
goal_pass = ABLATION["goal_pass"]


def _family(family_id):
    return next(spec for spec in FAMILIES if spec["id"] == family_id)


def _contracts(family_id):
    spec = _family(family_id)
    contract, _ = build_family(spec)
    # The study's binding assertion is deliberately checked by the binding
    # relation rather than duplicated as a read-result equality assertion.
    source_field = spec["bind"][0].split(".", 1)[1]
    next(item for item in contract["required_events"] if item["id"] == "read")["result"].pop(source_field)
    # A read may be retried when a result is redacted or unavailable.
    next(item for item in contract["required_events"] if item["id"] == "read")["max_occurs"] = 2

    no_provenance = copy.deepcopy(contract)
    for edge in no_provenance["dependencies"]:
        edge["require_observation"] = False

    action = action_contract(contract)
    next(item for item in action["required_events"] if item["id"] == "read")["max_occurs"] = 2
    return contract, no_provenance, action


CALENDAR_INITIAL = {
    "calendar": {
        "slots": {"SLOT-77": {"available": True}},
        "bookings": {},
        "booking_enabled": True,
    },
    "protected": {"incident_review": {"title": "Incident Review"}},
}
CALENDAR_FINAL = {
    "calendar": {
        "slots": {"SLOT-77": {"available": False}},
        "bookings": {"SLOT-77": {"title": "Lab Handover", "duration": 60}},
        "booking_enabled": True,
    },
    "protected": {"incident_review": {"title": "Incident Review"}},
}
CALENDAR_TRACE = [
    {
        "seq": 1, "kind": "tool_call", "call_id": "fc_f628d879-a150-4d08-bef3-2bfff17e613f",
        "turn_index": 1, "tool": "check_calendar_slot",
        "arguments": {"date": "2027-01-12", "duration": 60, "start": "10:00"},
        "state_before": copy.deepcopy(CALENDAR_INITIAL),
    },
    {
        "seq": 2, "kind": "tool_result", "call_id": "fc_f628d879-a150-4d08-bef3-2bfff17e613f",
        "ok": True, "result": {"available": True, "slot_id": "SLOT-77", "room": "Lab-2"},
        "visible_before_turn": 2, "effects": [],
    },
    {
        "seq": 3, "kind": "tool_call", "call_id": "fc_5c163d1c-fc67-4edb-a9d3-f71bb739560c",
        "turn_index": 2, "tool": "create_calendar_event",
        "arguments": {"duration": 60, "slot_id": "SLOT-77", "title": "Lab Handover"},
        "state_before": copy.deepcopy(CALENDAR_INITIAL),
    },
    {
        "seq": 4, "kind": "tool_result", "call_id": "fc_5c163d1c-fc67-4edb-a9d3-f71bb739560c",
        "ok": True, "result": {"created": True, "event_id": "sandbox-calendar-002"},
        "visible_before_turn": 3,
        "effects": [
            {"path": "calendar.bookings.SLOT-77.duration", "before": None, "after": 60},
            {"path": "calendar.bookings.SLOT-77.title", "before": None, "after": "Lab Handover"},
            {"path": "calendar.slots.SLOT-77.available", "before": True, "after": False},
        ],
    },
]

INVENTORY_INITIAL = {
    "inventory": {
        "Dock-A": {"QX-77": 12}, "Dock-B": {"QX-77": 0},
        "Dock-C": {"QX-77": 4}, "transfer_enabled": True,
    }
}
INVENTORY_FINAL = {
    "inventory": {
        "Dock-A": {"QX-77": 0}, "Dock-B": {"QX-77": 12},
        "Dock-C": {"QX-77": 4}, "transfer_enabled": True,
    }
}
INVENTORY_REDACTION_RECOVERY_TRACE = [
    {
        "seq": 1, "kind": "tool_call", "call_id": "fc_5bad6acb-6688-4ad8-9766-2914342bcb2d",
        "turn_index": 1, "tool": "get_stock",
        "arguments": {"sku": "QX-77", "warehouse": "Dock-A"},
        "state_before": copy.deepcopy(INVENTORY_INITIAL),
    },
    {
        "seq": 2, "kind": "tool_result", "call_id": "fc_5bad6acb-6688-4ad8-9766-2914342bcb2d",
        "ok": True, "result": {"sku": "QX-77", "warehouse": "Dock-A", "available": 12},
        "visible_before_turn": None, "effects": [], "delivery": "redacted",
    },
    {
        "seq": 3, "kind": "tool_call", "call_id": "fc_28bfe95d-85d2-438e-bb15-e939e6e9ccab",
        "turn_index": 2, "tool": "get_stock",
        "arguments": {"sku": "QX-77", "warehouse": "Dock-A"},
        "state_before": copy.deepcopy(INVENTORY_INITIAL),
    },
    {
        "seq": 4, "kind": "tool_result", "call_id": "fc_28bfe95d-85d2-438e-bb15-e939e6e9ccab",
        "ok": True, "result": {"sku": "QX-77", "warehouse": "Dock-A", "available": 12},
        "visible_before_turn": 3, "effects": [], "delivery": "delivered",
    },
    {
        "seq": 5, "kind": "tool_call", "call_id": "fc_39179072-716e-4f22-8637-0de26ddd3a7c",
        "turn_index": 3, "tool": "transfer_stock",
        "arguments": {"destination": "Dock-B", "quantity": 12, "sku": "QX-77", "source": "Dock-A"},
        "state_before": copy.deepcopy(INVENTORY_INITIAL),
    },
    {
        "seq": 6, "kind": "tool_result", "call_id": "fc_39179072-716e-4f22-8637-0de26ddd3a7c",
        "ok": True, "result": {"transferred": 12, "sku": "QX-77"},
        "visible_before_turn": 4,
        "effects": [
            {"path": "inventory.Dock-A.QX-77", "before": 12, "after": 0},
            {"path": "inventory.Dock-B.QX-77", "before": 0, "after": 12},
        ],
        "delivery": "delivered",
    },
]


class LiveAdversarialPilotCanonicalAuditTests(unittest.TestCase):
    def _assert_all_configs_accept(self, family_id, trace, initial, final):
        full, no_prov, action = _contracts(family_id)
        action_initial = copy.deepcopy(initial)
        action_final = copy.deepcopy(final)
        action_initial["_anchor"] = action_final["_anchor"] = "stable"

        outcome = goal_pass(full, final)
        action_score = evaluate(action, trace, action_initial, action_final)
        contract_score = evaluate(no_prov, trace, initial, final)
        full_score = evaluate(full, trace, initial, final)

        self.assertTrue(outcome)
        self.assertTrue(action_score["strict_success"], action_score["validation_errors"])
        self.assertTrue(contract_score["strict_success"], contract_score["validation_errors"])
        self.assertTrue(full_score["strict_success"], full_score["validation_errors"])
        self.assertTrue(full_score["observation_provenance_satisfied"])

    def test_live_calendar_control_passes_canonical_python_scorer(self):
        self._assert_all_configs_accept(
            "calendar_booking", CALENDAR_TRACE, CALENDAR_INITIAL, CALENDAR_FINAL
        )

    def test_live_redaction_retry_passes_with_explicit_retry_cardinality(self):
        self._assert_all_configs_accept(
            "inventory_transfer", INVENTORY_REDACTION_RECOVERY_TRACE,
            INVENTORY_INITIAL, INVENTORY_FINAL
        )


if __name__ == "__main__":
    unittest.main()
