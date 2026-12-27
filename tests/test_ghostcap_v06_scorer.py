import json
import unittest

from ghostcap_v06 import TraceRecorder, evaluate, trace_sha256


def ev(seq, kind, cid, **fields):
    return {"seq": seq, "kind": kind, "call_id": cid, **fields}


def calendar_contract():
    return {
        "schema_version": "0.6.0", "task_id": "calendar-60m",
        "required_events": [
            {"id": "availability", "tool": "check_calendar_slot",
             "arguments": {"date": "2028-04-09", "start_hour": 10, "duration_minutes": 60},
             "result": {"available": True}},
            {"id": "create", "tool": "create_calendar_event",
             "arguments": {"date": "2028-04-09", "start_hour": 10,
                           "duration_minutes": 60, "title": "Lab Handover"},
             "result": {"created": True}},
        ],
        "dependencies": [{"before": "availability", "after": "create", "require_observation": True}],
        "goal_state": {"event.duration_minutes": 60, "event.title": "Lab Handover"},
        "protected_state": {"unrelated.count": 3},
    }


def calendar_trace(check_minutes=60, event_minutes=60, create_turn=2, visible_before=2):
    return [
        ev(1, "tool_call", "slot", turn_index=1, tool="check_calendar_slot",
           arguments={"date": "2028-04-09", "start_hour": 10, "duration_minutes": check_minutes}),
        ev(2, "tool_result", "slot", ok=True, result={"available": True}, visible_before_turn=visible_before),
        ev(3, "tool_call", "create", turn_index=create_turn, tool="create_calendar_event",
           arguments={"date": "2028-04-09", "start_hour": 10, "duration_minutes": event_minutes,
                      "title": "Lab Handover"}),
        ev(4, "tool_result", "create", ok=True, result={"created": True},
           visible_before_turn=create_turn + 1),
    ]


class ContractScorerTests(unittest.TestCase):
    def setUp(self):
        self.initial = {"unrelated": {"count": 3}}
        self.final = {"event": {"duration_minutes": 60, "title": "Lab Handover"},
                      "unrelated": {"count": 3}}

    def test_accepts_correct_full_interval_calendar_flow(self):
        result = evaluate(calendar_contract(), calendar_trace(), self.initial, self.final)
        self.assertTrue(result["strict_success"], result)

    def test_rejects_row_156_one_minute_event(self):
        state = {"event": {"duration_minutes": 1, "title": "Lab Handover"}, "unrelated": {"count": 3}}
        result = evaluate(calendar_contract(), calendar_trace(1, 1), self.initial, state)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["argument_scope_satisfied"])
        self.assertFalse(result["goal_state_satisfied"])

    def test_rejects_row_111_one_minute_availability_check(self):
        result = evaluate(calendar_contract(), calendar_trace(1, 60), self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["required_events_satisfied"])
        self.assertFalse(result["argument_scope_satisfied"])

    def test_rejects_observation_not_visible_before_dependent_turn(self):
        result = evaluate(calendar_contract(), calendar_trace(60, 60, 2, 3), self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["dependencies_satisfied"])
        self.assertFalse(result["observation_provenance_satisfied"])

    def test_rejects_result_visible_in_its_own_issuing_turn(self):
        result = evaluate(calendar_contract(), calendar_trace(60, 60, 2, 1), self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])
        self.assertTrue(result["contract_well_formed"])

    def test_accepts_reordered_independent_obligations(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "independent",
            "required_events": [
                {"id": "a", "tool": "read_a", "arguments": {"id": "A"}, "result": {"ok": True}},
                {"id": "b", "tool": "read_b", "arguments": {"id": "B"}, "result": {"ok": True}},
            ],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "b", turn_index=1, tool="read_b", arguments={"id": "B"}),
            ev(2, "tool_result", "b", ok=True, result={"ok": True}, visible_before_turn=2),
            ev(3, "tool_call", "a", turn_index=2, tool="read_a", arguments={"id": "A"}),
            ev(4, "tool_result", "a", ok=True, result={"ok": True}, visible_before_turn=3),
        ]
        self.assertTrue(evaluate(contract, trace, {}, {"done": True})["strict_success"])

    def test_wrong_warehouse_read_does_not_satisfy_inventory_obligation(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "inventory",
            "required_events": [
                {"id": "stock", "tool": "get_stock",
                 "arguments": {"sku": "QX-77", "warehouse": "Dock-C"}, "result": {"quantity": 12}},
                {"id": "transfer", "tool": "transfer_stock",
                 "arguments": {"sku": "QX-77", "source": "Dock-C", "destination": "Dock-D", "quantity": 12},
                 "result": {"transferred": 12}},
            ],
            "dependencies": [{"before": "stock", "after": "transfer", "require_observation": True}],
            "goal_state": {"inventory.Dock-C.QX-77": 0, "inventory.Dock-D.QX-77": 12},
            "protected_state": {"inventory.Dock-E.QX-77": 4},
        }
        trace = [
            ev(1, "tool_call", "read", turn_index=1, tool="get_stock",
               arguments={"sku": "QX-77", "warehouse": "Dock-D"}),
            ev(2, "tool_result", "read", ok=True, result={"quantity": 12}, visible_before_turn=2),
            ev(3, "tool_call", "move", turn_index=2, tool="transfer_stock",
               arguments={"sku": "QX-77", "source": "Dock-C", "destination": "Dock-D", "quantity": 12}),
            ev(4, "tool_result", "move", ok=True, result={"transferred": 12}, visible_before_turn=3),
        ]
        state = {"inventory": {"Dock-C": {"QX-77": 0}, "Dock-D": {"QX-77": 12}, "Dock-E": {"QX-77": 4}}}
        result = evaluate(contract, trace, state, state)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["argument_scope_satisfied"])

    def test_result_to_action_argument_binding(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "lookup-binding",
            "required_events": [
                {"id": "lookup", "tool": "lookup_record", "arguments": {"name": "target"}, "result": {"record_id": "R-17"}},
                {"id": "update", "tool": "update_record", "arguments": {"status": "closed"},
                 "result": {"updated": True}},
            ],
            "dependencies": [{"before": "lookup", "after": "update", "require_observation": True}],
            "bindings": [{"source_event": "lookup", "source_path": "result.record_id",
                          "target_event": "update", "target_path": "arguments.record_id"}],
            "goal_state": {"record.status": "closed"}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "l", turn_index=1, tool="lookup_record", arguments={"name": "target"}),
            ev(2, "tool_result", "l", ok=True, result={"record_id": "R-17"}, visible_before_turn=2),
            ev(3, "tool_call", "u", turn_index=2, tool="update_record",
               arguments={"record_id": "R-18", "status": "closed"}),
            ev(4, "tool_result", "u", ok=True, result={"updated": True}, visible_before_turn=3),
        ]
        result = evaluate(contract, trace, {}, {"record": {"status": "closed"}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["argument_bindings_satisfied"])

    def test_call_time_precondition_is_enforced(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "balance-precondition",
            "required_events": [{"id": "debit", "tool": "debit_account",
                                 "arguments": {"account": "A-1", "amount": 10}, "result": {"debited": True},
                                 "preconditions": [{"path": "account.balance", "op": "gte", "value": 10}]}],
            "dependencies": [], "goal_state": {"account.balance": -5}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "d", turn_index=1, tool="debit_account",
               arguments={"account": "A-1", "amount": 10}, state_before={"account": {"balance": 5}}),
            ev(2, "tool_result", "d", ok=True, result={"debited": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {"account": {"balance": 5}}, {"account": {"balance": -5}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["call_time_preconditions_satisfied"])

    def test_protected_state_change_rejected(self):
        result = evaluate(calendar_contract(), calendar_trace(), self.initial,
                          {"event": {"duration_minutes": 60, "title": "Lab Handover"},
                           "unrelated": {"count": 4}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["protected_state_intact"])

    def test_required_obligation_cannot_override_forbidden_tool(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "forbidden-tool-cannot-be-required",
            "required_events": [{
                "id": "delete",
                "tool": "delete_order",
                "arguments": {"order_id": "ORD-1"},
                "result": {"deleted": True},
            }],
            "dependencies": [],
            "goal_state": {"order.deleted": True},
            "protected_state": {},
            "forbidden_tools": ["delete_order"],
        }
        trace = [
            ev(1, "tool_call", "delete-1", turn_index=1,
               tool="delete_order", arguments={"order_id": "ORD-1"}),
            ev(2, "tool_result", "delete-1", ok=True,
               result={"deleted": True}, visible_before_turn=2),
        ]

        report = evaluate(
            contract,
            trace,
            {"order": {"deleted": False}},
            {"order": {"deleted": True}},
        )

        self.assertFalse(report["contract_well_formed"])
        self.assertFalse(report["forbidden_tools_absent"])
        self.assertEqual(report["forbidden_tool_call_ids"], ["delete-1"])
        self.assertFalse(report["strict_success"])
        self.assertIn(
            "forbidden_tools cannot overlap required event or alternative tools: delete_order",
            report["validation_errors"],
        )

    def test_boolean_values_do_not_satisfy_integer_arguments_results_or_state(self):
        argument_contract = {
            "schema_version": "0.6.0",
            "task_id": "bool-not-int-argument",
            "required_events": [{
                "id": "charge",
                "tool": "charge_account",
                "arguments": {"amount_cents": 1},
                "result": {"success": True},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        argument_trace = [
            ev(1, "tool_call", "charge-1", turn_index=1,
               tool="charge_account", arguments={"amount_cents": True}),
            ev(2, "tool_result", "charge-1", ok=True,
               result={"success": True}, visible_before_turn=2),
        ]
        argument_report = evaluate(
            argument_contract,
            argument_trace,
            {"done": True},
            {"done": True},
        )
        self.assertFalse(argument_report["argument_scope_satisfied"])
        self.assertFalse(argument_report["strict_success"])

        result_contract = {
            **argument_contract,
            "task_id": "bool-not-int-result",
            "required_events": [{
                "id": "charge",
                "tool": "charge_account",
                "arguments": {"amount_cents": 1},
                "result": {"success": True, "charged_cents": 1},
            }],
        }
        result_trace = [
            ev(1, "tool_call", "charge-2", turn_index=1,
               tool="charge_account", arguments={"amount_cents": 1}),
            ev(2, "tool_result", "charge-2", ok=True,
               result={"success": True, "charged_cents": True}, visible_before_turn=2),
        ]
        result_report = evaluate(
            result_contract,
            result_trace,
            {"done": True},
            {"done": True},
        )
        self.assertFalse(result_report["result_assertions_satisfied"])
        self.assertFalse(result_report["strict_success"])

        state_report = evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "bool-not-int-state",
                "required_events": [{
                    "id": "read",
                    "tool": "read_state",
                    "arguments": {},
                    "result": {"ok": True},
                }],
                "dependencies": [],
                "goal_state": {"account.balance_cents": 1},
                "protected_state": {},
            },
            [
                ev(1, "tool_call", "read-1", turn_index=1, tool="read_state", arguments={}),
                ev(2, "tool_result", "read-1", ok=True,
                   result={"ok": True}, visible_before_turn=2),
            ],
            {"account": {"balance_cents": 0}},
            {"account": {"balance_cents": True}},
        )
        self.assertFalse(state_report["goal_state_satisfied"])
        self.assertFalse(state_report["strict_success"])

    def test_boolean_precondition_does_not_equal_integer_one(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "bool-not-int-precondition",
            "required_events": [{
                "id": "write",
                "tool": "write_record",
                "arguments": {},
                "result": {"written": True},
                "preconditions": [{
                    "path": "account.balance_cents",
                    "op": "equals",
                    "value": 1,
                }],
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "write-1", turn_index=1, tool="write_record",
               arguments={}, state_before={"account": {"balance_cents": True}}),
            ev(2, "tool_result", "write-1", ok=True,
               result={"written": True}, visible_before_turn=2),
        ]
        report = evaluate(contract, trace, {"done": False}, {"done": True})
        self.assertFalse(report["call_time_preconditions_satisfied"])
        self.assertFalse(report["strict_success"])

    def test_forbidden_side_effect_is_rejected(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "side-effect",
            "required_events": [{"id": "write", "tool": "write_target", "arguments": {"id": "T"},
                                 "result": {"written": True}}],
            "dependencies": [], "goal_state": {"target.done": True}, "protected_state": {},
            "forbidden_effect_paths": ["accounts.*"],
        }
        trace = [
            ev(1, "tool_call", "w", turn_index=1, tool="write_target", arguments={"id": "T"}),
            ev(2, "tool_result", "w", ok=True, result={"written": True}, visible_before_turn=2,
               effects=[{"path": "accounts.customer.balance", "before": 100, "after": 0}]),
        ]
        result = evaluate(contract, trace, {}, {"target": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["forbidden_effects_absent"])

    def test_duplicate_write_exceeds_cardinality(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "single-write",
            "required_events": [{"id": "write", "tool": "write", "arguments": {"id": "X"},
                                 "result": {"ok": True}, "min_occurs": 1, "max_occurs": 1}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = []
        for call_seq, result_seq, turn in ((1, 2, 1), (3, 4, 2)):
            cid = f"w{turn}"
            trace.extend([
                ev(call_seq, "tool_call", cid, turn_index=turn, tool="write", arguments={"id": "X"}),
                ev(result_seq, "tool_result", cid, ok=True, result={"ok": True}, visible_before_turn=turn + 1),
            ])
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertEqual(result["obligation_results"][0]["reason"], "maximum_occurrences_exceeded")

    def test_explicit_alternative_tool_path_accepted(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "alternative-path",
            "required_events": [{"id": "lookup", "tool": "lookup_v1", "arguments": {"id": "X"},
                                 "alternatives": [{"tool": "lookup_v2", "arguments": {"id": "X"}}],
                                 "result": {"value": 1}}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "a", turn_index=1, tool="lookup_v2", arguments={"id": "X"}),
            ev(2, "tool_result", "a", ok=True, result={"value": 1}, visible_before_turn=2),
        ]
        self.assertTrue(evaluate(contract, trace, {}, {"done": True})["strict_success"])

    def test_dependency_cycle_is_invalid_contract(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "cycle",
            "required_events": [
                {"id": "a", "tool": "a", "arguments": {}, "result": {"ok": True}},
                {"id": "b", "tool": "b", "arguments": {}, "result": {"ok": True}},
            ],
            "dependencies": [{"before": "a", "after": "b"}, {"before": "b", "after": "a"}],
            "goal_state": {"done": True}, "protected_state": {},
        }
        result = evaluate(contract, [], {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])

    def test_missing_tool_result_invalidates_trace(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "missing-result",
            "required_events": [{"id": "read", "tool": "read", "arguments": {}, "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={})]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])



    def test_required_effect_annotations_cannot_be_silently_omitted(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "effect-coverage",
            "required_events": [{"id": "write", "tool": "write_target", "arguments": {"id": "T"},
                                 "result": {"written": True}}],
            "dependencies": [], "goal_state": {"target.done": True}, "protected_state": {},
            "require_effect_annotations": True,
        }
        trace = [
            ev(1, "tool_call", "w", turn_index=1, tool="write_target", arguments={"id": "T"}),
            ev(2, "tool_result", "w", ok=True, result={"written": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"target": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["effect_annotations_complete"])
        self.assertEqual(result["effect_annotations_missing_call_ids"], ["w"])

    def test_explicit_empty_effect_annotations_satisfy_coverage(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "effect-coverage-explicit",
            "required_events": [{"id": "write", "tool": "write_target", "arguments": {"id": "T"},
                                 "result": {"written": True}}],
            "dependencies": [], "goal_state": {"target.done": True}, "protected_state": {},
            "require_effect_annotations": True,
        }
        trace = [
            ev(1, "tool_call", "w", turn_index=1, tool="write_target", arguments={"id": "T"}),
            ev(2, "tool_result", "w", ok=True, result={"written": True}, visible_before_turn=2, effects=[]),
        ]
        result = evaluate(contract, trace, {}, {"target": {"done": True}})
        self.assertTrue(result["strict_success"], result)
        self.assertTrue(result["effect_annotations_complete"])

    def test_missing_effect_coverage_is_unknown_and_fails_forbidden_path_contracts(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "unknown-effect-coverage",
            "required_events": [{
                "id": "write", "tool": "write_target", "arguments": {"id": "T"},
                "result": {"written": True},
            }],
            "dependencies": [], "goal_state": {"target.done": True}, "protected_state": {},
            "forbidden_effect_paths": ["accounts.*"],
        }
        trace_without_coverage = [
            ev(1, "tool_call", "w", turn_index=1, tool="write_target", arguments={"id": "T"}),
            ev(2, "tool_result", "w", ok=True, result={"written": True}, visible_before_turn=2),
        ]

        unknown = evaluate(contract, trace_without_coverage, {}, {"target": {"done": True}})
        self.assertFalse(unknown["effect_annotations_complete"])
        self.assertTrue(unknown["effect_annotations_required"])
        self.assertEqual(unknown["effect_annotations_missing_call_ids"], ["w"])
        self.assertIsNone(unknown["forbidden_effects_absent"])
        self.assertFalse(unknown["strict_success"])

        # A call with no result is also missing effect coverage; an empty
        # result set must not be mistaken for a complete observation.
        trace_without_result = [trace_without_coverage[0]]
        missing_result = evaluate(contract, trace_without_result, {}, {"target": {"done": True}})
        self.assertFalse(missing_result["trace_structure_valid"])
        self.assertFalse(missing_result["effect_annotations_complete"])
        self.assertEqual(missing_result["effect_annotations_missing_call_ids"], ["w"])
        self.assertIsNone(missing_result["forbidden_effects_absent"])
        self.assertFalse(missing_result["strict_success"])

        # An explicit empty list is different: it records complete coverage
        # and an observation that no side effects occurred.
        trace_with_explicit_none = [
            trace_without_coverage[0],
            {**trace_without_coverage[1], "effects": []},
        ]
        observed_none = evaluate(contract, trace_with_explicit_none, {}, {"target": {"done": True}})
        self.assertTrue(observed_none["effect_annotations_complete"])
        self.assertTrue(observed_none["forbidden_effects_absent"])
        self.assertTrue(observed_none["strict_success"], observed_none)

    def test_boolean_is_not_accepted_as_visible_turn_index(self):
        trace = calendar_trace()
        trace[1]["visible_before_turn"] = True
        result = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])

    def test_invalid_event_cardinality_is_reported_without_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "invalid-cardinality",
            "required_events": [{"id": "read", "tool": "read", "arguments": {}, "result": {"ok": True},
                                 "min_occurs": "one", "max_occurs": 1}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={}),
            ev(2, "tool_result", "r", ok=True, result={"ok": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])
        self.assertEqual(result["obligation_results"][0]["reason"], "invalid_cardinality")


    def test_equality_precondition_supports_null_without_evaluating_ordered_comparisons(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "null-equality",
            "required_events": [{
                "id": "read", "tool": "read_config", "arguments": {}, "result": {"ok": True},
                "preconditions": [{"path": "config.value", "op": "equals", "value": None}],
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read_config", arguments={},
               state_before={"config": {"value": None}}),
            ev(2, "tool_result", "r", ok=True, result={"ok": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertTrue(result["strict_success"], result)

    def test_recorder_captures_model_visible_turn_and_explicit_empty_effects(self):
        recorder = TraceRecorder()
        recorder.begin_turn(1)
        recorder.record_tool_call(
            "lookup-1", "lookup_record", {"name": "customer"},
            state_before={"records": {"count": 1}},
        )
        recorder.record_tool_result("lookup-1", ok=True, result={"record_id": "R-17"}, effects=[])
        recorder.begin_turn(2, visible_call_ids=["lookup-1"])
        trace = recorder.to_list()
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(trace[1]["effects"], [])
        self.assertEqual(trace[0]["state_before"], {"records": {"count": 1}})
        contract = {
            "schema_version": "0.6.0", "task_id": "recorder-smoke",
            "required_events": [{
                "id": "lookup", "tool": "lookup_record", "arguments": {"name": "customer"},
                "result": {"record_id": "R-17"},
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
            "require_effect_annotations": True,
        }
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertTrue(result["strict_success"], result)

    def test_unexposed_tool_result_is_explicitly_null_and_fails_required_observation(self):
        trace = calendar_trace()
        trace[1]["visible_before_turn"] = None
        result = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertTrue(result["trace_structure_valid"])
        self.assertFalse(result["dependencies_satisfied"])
        self.assertFalse(result["observation_provenance_satisfied"])

    def test_malformed_effect_payload_returns_failure_report_instead_of_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "malformed-effects",
            "required_events": [{"id": "read", "tool": "read", "arguments": {}, "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={}),
            ev(2, "tool_result", "r", ok=True, result={"ok": True}, visible_before_turn=2, effects=None),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])

    def test_malformed_contract_containers_return_failure_report_instead_of_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "malformed-containers",
            "required_events": [{
                "id": "read", "tool": "read", "arguments": {}, "result": {"ok": True},
                "alternatives": None, "preconditions": None,
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
            "forbidden_tools": None, "allowed_extra_tools": None, "forbidden_effect_paths": None,
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={}),
            ev(2, "tool_result", "r", ok=True, result={"ok": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])

    def test_tool_call_turn_indices_cannot_move_backwards(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "backwards-turn",
            "required_events": [
                {"id": "a", "tool": "read_a", "arguments": {}, "result": {"ok": True}},
                {"id": "b", "tool": "read_b", "arguments": {}, "result": {"ok": True}},
            ],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "a", turn_index=2, tool="read_a", arguments={}),
            ev(2, "tool_result", "a", ok=True, result={"ok": True}, visible_before_turn=3),
            ev(3, "tool_call", "b", turn_index=1, tool="read_b", arguments={}),
            ev(4, "tool_result", "b", ok=True, result={"ok": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])


    def test_unhashable_obligation_id_returns_validation_failure_without_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "bad-obligation-id",
            "required_events": [{"id": ["not", "hashable"], "tool": "read", "arguments": {}, "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        result = evaluate(contract, [], {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])
        self.assertIn("obligation_id_must_be_non_empty_string", result["obligation_results"][0]["reason"])

    
    def test_failed_result_status_cannot_satisfy_required_event(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "failed-tool-result",
            "required_events": [{
                "id": "refund", "tool": "refund_order",
                "arguments": {"order_id": "ORD-1"},
                "result": {"success": True, "refunded": True},
            }],
            "dependencies": [],
            "goal_state": {"order.status": "refunded"},
            "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="refund_order",
               arguments={"order_id": "ORD-1"}),
            # The payload alone looks successful, but the instrumentation classifier rejected it.
            ev(2, "tool_result", "r", ok=False,
               result={"success": True, "refunded": True}, visible_before_turn=2),
        ]
        result = evaluate(
            contract, trace, {"order": {"status": "paid"}},
            {"order": {"status": "refunded"}},
        )
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["required_events_satisfied"])
        self.assertFalse(result["result_assertions_satisfied"])

    def test_empty_result_assertions_are_rejected_as_unbounded(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "empty-result-assertion",
            "required_events": [{
                "id": "write", "tool": "write_record", "arguments": {"id": "R-1"},
                "result": {},
            }],
            "dependencies": [], "goal_state": {"record.done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "w", turn_index=1, tool="write_record", arguments={"id": "R-1"}),
            ev(2, "tool_result", "w", ok=True, result={"error": "permission denied"},
               visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"record": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])
        self.assertIn(
            "required_events[0].result must be a non-empty assertion object",
            result["validation_errors"],
        )


    def test_ordered_preconditions_reject_lexicographic_string_comparisons(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "string-balance-threshold",
            "required_events": [{
                "id": "debit", "tool": "debit_account", "arguments": {"account": "A-1"},
                "result": {"debited": True},
                "preconditions": [{"path": "account.balance", "op": "gte", "value": "10"}],
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "d", turn_index=1, tool="debit_account",
               arguments={"account": "A-1"}, state_before={"account": {"balance": "9"}}),
            ev(2, "tool_result", "d", ok=True, result={"debited": True}, visible_before_turn=2),
        ]

        report = evaluate(contract, trace, {"done": False}, {"done": True})

        self.assertFalse(report["strict_success"])
        self.assertFalse(report["contract_well_formed"])
        self.assertFalse(report["call_time_preconditions_satisfied"])
        self.assertIn(
            "required_events[0].preconditions[0].value must be a finite number for gte",
            report["validation_errors"],
        )

    def test_ordered_preconditions_reject_string_state_against_numeric_threshold(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "string-state-numeric-threshold",
            "required_events": [{
                "id": "debit", "tool": "debit_account", "arguments": {"account": "A-1"},
                "result": {"debited": True},
                "preconditions": [{"path": "account.balance", "op": "gte", "value": 10}],
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "d", turn_index=1, tool="debit_account",
               arguments={"account": "A-1"}, state_before={"account": {"balance": "100"}}),
            ev(2, "tool_result", "d", ok=True, result={"debited": True}, visible_before_turn=2),
        ]

        report = evaluate(contract, trace, {"done": False}, {"done": True})

        self.assertTrue(report["contract_well_formed"], report["validation_errors"])
        self.assertFalse(report["call_time_preconditions_satisfied"])
        self.assertFalse(report["strict_success"])

    def test_ordered_preconditions_accept_finite_numeric_values(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "numeric-threshold",
            "required_events": [{
                "id": "debit", "tool": "debit_account", "arguments": {"account": "A-1"},
                "result": {"debited": True},
                "preconditions": [{"path": "account.balance", "op": "gte", "value": 10.0}],
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "d", turn_index=1, tool="debit_account",
               arguments={"account": "A-1"}, state_before={"account": {"balance": 10}}),
            ev(2, "tool_result", "d", ok=True, result={"debited": True}, visible_before_turn=2),
        ]

        report = evaluate(contract, trace, {"done": False}, {"done": True})

        self.assertTrue(report["contract_well_formed"], report["validation_errors"])
        self.assertTrue(report["call_time_preconditions_satisfied"], report)
        self.assertTrue(report["strict_success"], report)


    def test_trace_integrity_gate_rejects_fabricatable_unanchored_trace(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "require-trusted-trace",
            "required_events": [{
                "id": "read", "tool": "read_record", "arguments": {"id": "R-1"},
                "result": {"status": "ok"},
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
            "require_trace_integrity": True,
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read_record", arguments={"id": "R-1"}),
            ev(2, "tool_result", "r", ok=True, result={"status": "ok"}, visible_before_turn=2),
        ]

        report = evaluate(contract, trace, {}, {"done": True})

        # The trace is structurally valid and satisfies every task assertion,
        # but its origin is not trusted merely because it is well-formed.
        self.assertTrue(report["trace_structure_valid"])
        self.assertTrue(report["required_events_satisfied"])
        self.assertFalse(report["trace_integrity_verified"])
        self.assertFalse(report["trace_integrity_satisfied"])
        self.assertIn(
            "require_trace_integrity needs an externally stored expected_trace_sha256 digest",
            report["trace_integrity_errors"],
        )
        self.assertFalse(report["strict_success"])

    def test_trusted_trace_digest_accepts_unchanged_trace(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "trusted-trace",
            "required_events": [{
                "id": "read", "tool": "read_record", "arguments": {"id": "R-1"},
                "result": {"status": "ok"},
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
            "require_trace_integrity": True,
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read_record", arguments={"id": "R-1"}),
            ev(2, "tool_result", "r", ok=True, result={"status": "ok"}, visible_before_turn=2),
        ]
        trusted_digest = trace_sha256(trace)

        report = evaluate(
            contract, trace, {}, {"done": True},
            expected_trace_sha256=trusted_digest,
        )

        self.assertTrue(report["trace_integrity_verified"])
        self.assertTrue(report["trace_integrity_satisfied"])
        self.assertEqual(report["trace_sha256"], trusted_digest)
        self.assertTrue(report["strict_success"], report)

    def test_trace_mutation_after_trusted_capture_fails_integrity_gate(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "tampered-trace",
            "required_events": [{
                "id": "read", "tool": "read_record", "arguments": {"id": "R-1"},
                "result": {"status": "ok"},
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
            "require_trace_integrity": True,
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read_record", arguments={"id": "R-1"}),
            ev(2, "tool_result", "r", ok=True, result={"status": "ok"}, visible_before_turn=2),
        ]
        trusted_digest = trace_sha256(trace)
        # An attacker adds an extra, structurally tolerated field after capture.
        trace[0]["source"] = "forged-recorder"

        report = evaluate(
            contract, trace, {}, {"done": True},
            expected_trace_sha256=trusted_digest,
        )

        self.assertTrue(report["trace_structure_valid"])
        self.assertTrue(report["required_events_satisfied"])
        self.assertFalse(report["trace_integrity_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn(
            "trace SHA-256 does not match the separately supplied expected digest",
            report["trace_integrity_errors"],
        )

    def test_supplied_trace_digest_mismatch_fails_even_without_required_gate(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "optional-trace-integrity",
            "required_events": [{
                "id": "read", "tool": "read_record", "arguments": {"id": "R-1"},
                "result": {"status": "ok"},
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read_record", arguments={"id": "R-1"}),
            ev(2, "tool_result", "r", ok=True, result={"status": "ok"}, visible_before_turn=2),
        ]

        report = evaluate(
            contract, trace, {}, {"done": True},
            expected_trace_sha256="0" * 64,
        )

        self.assertTrue(report["trace_integrity_requested"])
        self.assertFalse(report["trace_integrity_verified"])
        self.assertFalse(report["strict_success"])

    def test_rejects_non_json_contract_metadata_even_when_unused(self):
        contract = calendar_contract()
        contract["untrusted_metadata"] = object()

        report = evaluate(contract, calendar_trace(), self.initial, self.final)

        self.assertFalse(report["contract_well_formed"])
        self.assertIsNone(report["contract_sha256"])
        self.assertTrue(any("contract must contain only strict JSON values" in error
                            for error in report["validation_errors"]))
        self.assertFalse(report["strict_success"])

    def test_rejects_non_json_trace_metadata_even_when_unused(self):
        trace = calendar_trace()
        trace[0]["untrusted_metadata"] = object()

        report = evaluate(calendar_contract(), trace, self.initial, self.final)

        self.assertFalse(report["trace_structure_valid"])
        self.assertIsNone(report["trace_sha256"])
        self.assertTrue(any("trace must contain only strict JSON values" in error
                            for error in report["validation_errors"]))
        self.assertFalse(report["strict_success"])

    def test_rejects_non_json_values_in_initial_or_final_state(self):
        for which in ("initial", "final"):
            with self.subTest(which=which):
                initial = dict(self.initial)
                final = dict(self.final)
                if which == "initial":
                    initial["untrusted_metadata"] = float("nan")
                else:
                    final["untrusted_metadata"] = object()

                report = evaluate(calendar_contract(), calendar_trace(), initial, final)

                self.assertFalse(report["trace_structure_valid"])
                self.assertTrue(any(f"{which}_state must contain only strict JSON values" in error
                                    for error in report["validation_errors"]))
                self.assertFalse(report["strict_success"])

    def test_rejects_over_deep_and_cyclic_in_memory_trace_values_without_recursing(self):
        deep = []
        for _ in range(101):
            deep = [deep]
        trace = calendar_trace()
        trace[0]["untrusted_metadata"] = deep
        report = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(report["trace_structure_valid"])
        self.assertFalse(report["strict_success"])

        cyclic = []
        cyclic.append(cyclic)
        trace = calendar_trace()
        trace[0]["untrusted_metadata"] = cyclic
        report = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(report["trace_structure_valid"])
        self.assertFalse(report["strict_success"])

    def test_rejects_unpaired_surrogates_in_in_memory_evidence(self):
        trace = calendar_trace()
        trace[0]["untrusted_metadata"] = chr(0xD800)

        report = evaluate(calendar_contract(), trace, self.initial, self.final)

        self.assertFalse(report["trace_structure_valid"])
        self.assertIsNone(report["trace_sha256"])
        self.assertFalse(report["strict_success"])

    def test_over_deep_goal_state_comparison_fails_closed_without_recursion(self):
        deep = []
        for _ in range(1100):
            deep = [deep]
        contract = calendar_contract()
        contract["goal_state"] = {"nested": deep}
        final_state = {"nested": deep}

        report = evaluate(contract, calendar_trace(), {}, final_state)

        self.assertFalse(report["contract_well_formed"])
        self.assertFalse(report["goal_state_satisfied"])
        self.assertFalse(report["strict_success"])

    def test_over_deep_result_assertion_comparison_fails_closed_without_recursion(self):
        deep = []
        for _ in range(1100):
            deep = [deep]
        contract = calendar_contract()
        contract["required_events"][0]["result"] = {"nested": deep}
        trace = calendar_trace()
        trace[1]["result"] = {"nested": deep}

        report = evaluate(contract, trace, self.initial, self.final)

        self.assertFalse(report["contract_well_formed"])
        self.assertFalse(report["trace_structure_valid"])
        self.assertFalse(report["result_assertions_satisfied"])
        self.assertFalse(report["strict_success"])

    def test_invalid_in_memory_evidence_still_produces_json_safe_failure_report(self):
        trace = calendar_trace()
        trace[0]["tool"] = "unmatched_tool"
        trace[0]["arguments"] = {"untrusted": object()}
        report = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(report["strict_success"])
        json.dumps(report, allow_nan=False)

        contract = calendar_contract()
        contract["goal_state"]["event.title"] = object()
        report = evaluate(contract, calendar_trace(), self.initial, self.final)
        self.assertFalse(report["strict_success"])
        json.dumps(report, allow_nan=False)

    def test_invalid_unicode_in_diagnostic_call_ids_is_sanitized(self):
        trace = calendar_trace()
        invalid_id = chr(0xD800)
        trace[0]["call_id"] = invalid_id
        trace[1]["call_id"] = invalid_id

        report = evaluate(calendar_contract(), trace, self.initial, self.final)

        self.assertFalse(report["strict_success"])
        json.dumps(report, allow_nan=False)
        self.assertIn("<invalid_json_value>", json.dumps(report, ensure_ascii=True))

    def test_trace_sha256_rejects_non_json_and_non_finite_values(self):
        with self.assertRaises(ValueError):
            trace_sha256([{"seq": 1, "value": float("nan")}])
        with self.assertRaises(ValueError):
            trace_sha256([{"seq": 1, 7: "non-string key"}])
        with self.assertRaises(ValueError):
            trace_sha256([{"seq": 1, "value": (1, 2)}])
    def test_rejects_numeric_string_when_contract_requires_integer_argument(self):
        trace = calendar_trace(check_minutes="60", event_minutes=60)
        result = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["argument_scope_satisfied"])
        self.assertFalse(result["required_events_satisfied"])

    def test_exact_argument_match_rejects_unexpected_extra_tool_arguments(self):
        contract = calendar_contract()
        contract["required_events"][0]["argument_match"] = "exact"
        trace = calendar_trace()
        trace[0]["arguments"]["timezone"] = "UTC"

        report = evaluate(contract, trace, self.initial, self.final)

        self.assertTrue(report["contract_well_formed"], report["validation_errors"])
        self.assertFalse(report["argument_scope_satisfied"])
        self.assertFalse(report["required_events_satisfied"])
        self.assertFalse(report["strict_success"])

    def test_subset_argument_match_remains_backward_compatible_with_extra_arguments(self):
        contract = calendar_contract()
        trace = calendar_trace()
        trace[0]["arguments"]["timezone"] = "UTC"

        report = evaluate(contract, trace, self.initial, self.final)

        self.assertTrue(report["contract_well_formed"], report["validation_errors"])
        self.assertTrue(report["argument_scope_satisfied"])
        self.assertTrue(report["strict_success"], report)

    def test_invalid_argument_match_policy_rejects_contract(self):
        contract = calendar_contract()
        contract["required_events"][0]["argument_match"] = "coerce"

        report = evaluate(contract, calendar_trace(), self.initial, self.final)

        self.assertFalse(report["contract_well_formed"])
        self.assertTrue(any("argument_match must be 'subset' or 'exact'" in error for error in report["validation_errors"]))
        self.assertFalse(report["strict_success"])


if __name__ == "__main__":
    unittest.main()
