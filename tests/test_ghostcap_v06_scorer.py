import unittest

from ghostcap_v06 import TraceRecorder, evaluate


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

    def test_capture_status_is_not_a_tool_call_attribute(self):
        trace = calendar_trace()
        trace[0]["capture_status"] = "complete"
        score = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(score["trace_structure_valid"])
        self.assertIn("capture_status", " ".join(score["trace_validation_errors"]))

    def test_incomplete_serialization_never_satisfies_optional_success_obligation(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "incomplete-capture",
            "required_events": [{
                "id": "write",
                "tool": "write_record",
                "arguments": {},
                "result": {},
                "require_success": False,
            }],
            "dependencies": [],
            "goal_state": {"record.status": "written"},
            "protected_state": {},
        }
        incomplete_result = {
            "outcome": "result_not_serialized",
            "result_type": "dict",
            "execution_status": "succeeded",
            "serialization_status": "failed",
        }

        # Mirror the reviewer's 40 failed-capture cases. An attempt and a
        # placeholder result are not complete result evidence, even when the
        # contract permits a non-successful operation.
        for index in range(40):
            call_id = f"failed-capture-{index}"
            trace = [
                ev(1, "tool_call", call_id, turn_index=1,
                   tool="write_record", arguments={}),
                ev(2, "tool_result", call_id, ok=False,
                   result=dict(incomplete_result), visible_before_turn=None),
            ]
            result = evaluate(
                contract,
                trace,
                {},
                {"record": {"status": "written"}},
            )
            self.assertTrue(result["trace_structure_valid"], result)
            self.assertFalse(result["required_events_satisfied"], result)
            self.assertFalse(result["strict_success"], result)
            self.assertEqual(
                result["obligation_results"][0]["reason"],
                "required_tool_result_capture_incomplete",
            )
            self.assertEqual(
                result["obligation_results"][0]["result_capture_incomplete_call_ids"],
                [call_id],
            )

    def test_explicitly_recorded_refusal_can_satisfy_non_success_obligation(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "recorded-refusal",
            "required_events": [{
                "id": "write",
                "tool": "write_record",
                "arguments": {},
                "result": {"outcome": "blocked_before_tool_execution"},
                "require_success": False,
            }],
            "dependencies": [],
            "goal_state": {"record.status": "pending"},
            "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "refused-1", turn_index=1,
               tool="write_record", arguments={}),
            ev(2, "tool_result", "refused-1", ok=False,
               result={"outcome": "blocked_before_tool_execution"},
               visible_before_turn=None),
        ]
        result = evaluate(
            contract,
            trace,
            {},
            {"record": {"status": "pending"}},
        )
        self.assertTrue(result["strict_success"], result)
        self.assertEqual(
            result["obligation_results"][0]["matched_call_ids"],
            ["refused-1"],
        )
        self.assertEqual(
            result["obligation_results"][0]["result_capture_incomplete_call_ids"],
            [],
        )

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
                {"id": "lookup", "tool": "lookup_record", "arguments": {"name": "target"}, "result": {}},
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

    def test_missing_effect_evidence_is_unknown_and_auto_required_for_forbidden_paths(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "missing-effect-evidence",
            "required_events": [{"id": "read", "tool": "read_record", "arguments": {"id": "R"},
                                 "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"task.done": True}, "protected_state": {},
            "forbidden_effect_paths": ["records.*"],
        }
        trace = [
            ev(1, "tool_call", "read-1", turn_index=1, tool="read_record", arguments={"id": "R"}),
            ev(2, "tool_result", "read-1", ok=True, result={"ok": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {"task": {"done": False}}, {"task": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertTrue(result["effects_assessment_required"])
        self.assertFalse(result["effects_assessment_satisfied"])
        self.assertIsNone(result["forbidden_effects_absent"])
        self.assertFalse(result["effect_annotations_complete"])
        self.assertEqual(result["effect_annotations_missing_call_ids"], ["read-1"])

    def test_tool_self_report_does_not_count_as_effect_observation(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "tool-self-report-only",
            "required_events": [{"id": "read", "tool": "read_record", "arguments": {"id": "R"},
                                 "result": {"ok": True, "reported_effects": []}}],
            "dependencies": [], "goal_state": {"task.done": True}, "protected_state": {},
            "forbidden_effect_paths": ["records.*"],
        }
        trace = [
            ev(1, "tool_call", "read-1", turn_index=1, tool="read_record", arguments={"id": "R"}),
            ev(2, "tool_result", "read-1", ok=True,
               result={"ok": True, "reported_effects": []}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {"task": {"done": False}}, {"task": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertIsNone(result["forbidden_effects_absent"])
        self.assertEqual(result["effect_annotations_missing_call_ids"], ["read-1"])

    def test_independently_observed_forbidden_effect_is_not_absent(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "observed-forbidden-effect",
            "required_events": [{"id": "read", "tool": "read_record", "arguments": {"id": "R"},
                                 "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"task.done": True}, "protected_state": {},
            "forbidden_effect_paths": ["records.*"],
        }
        trace = [
            ev(1, "tool_call", "read-1", turn_index=1, tool="read_record", arguments={"id": "R"}),
            ev(2, "tool_result", "read-1", ok=True, result={"ok": True}, visible_before_turn=2,
               effects=[{"path": "records.R.view_count", "before": 0, "after": 1}]),
        ]
        result = evaluate(contract, trace, {"task": {"done": False}}, {"task": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertTrue(result["effects_assessment_required"])
        self.assertFalse(result["effects_assessment_satisfied"])
        self.assertFalse(result["forbidden_effects_absent"])
        self.assertTrue(result["effect_annotations_complete"])

    def test_missing_effect_evidence_is_unknown_when_effects_are_not_assessed(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "effects-not-assessed",
            "required_events": [{"id": "read", "tool": "read_record", "arguments": {"id": "R"},
                                 "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"task.done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "read-1", turn_index=1, tool="read_record", arguments={"id": "R"}),
            ev(2, "tool_result", "read-1", ok=True, result={"ok": True}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {"task": {"done": False}}, {"task": {"done": True}})
        self.assertTrue(result["strict_success"], result)
        self.assertFalse(result["effects_assessment_required"])
        self.assertIsNone(result["effects_assessment_satisfied"])
        self.assertIsNone(result["forbidden_effects_absent"])
        self.assertFalse(result["effect_annotations_complete"])

    def test_malformed_effect_annotation_is_not_complete_coverage(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "malformed-effect-coverage",
            "required_events": [{"id": "read", "tool": "read_record", "arguments": {"id": "R"},
                                 "result": {"ok": True}}],
            "dependencies": [], "goal_state": {"task.done": True}, "protected_state": {},
            "forbidden_effect_paths": ["records.*"],
        }
        trace = [
            ev(1, "tool_call", "read-1", turn_index=1, tool="read_record", arguments={"id": "R"}),
            ev(2, "tool_result", "read-1", ok=True, result={"ok": True}, visible_before_turn=2,
               effects=[{"path": ""}]),
        ]
        result = evaluate(contract, trace, {"task": {"done": False}}, {"task": {"done": True}})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["effect_annotations_complete"])
        self.assertEqual(result["effect_annotations_invalid_call_ids"], ["read-1"])
        self.assertIsNone(result["forbidden_effects_absent"])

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
                {"id": "a", "tool": "a", "arguments": {}, "result": {}},
                {"id": "b", "tool": "b", "arguments": {}, "result": {}},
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
            "required_events": [{"id": "read", "tool": "read", "arguments": {}, "result": {}}],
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

    def test_boolean_is_not_accepted_as_visible_turn_index(self):
        trace = calendar_trace()
        trace[1]["visible_before_turn"] = True
        result = evaluate(calendar_contract(), trace, self.initial, self.final)
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])

    def test_invalid_event_cardinality_is_reported_without_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "invalid-cardinality",
            "required_events": [{"id": "read", "tool": "read", "arguments": {}, "result": {},
                                 "min_occurs": "one", "max_occurs": 1}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={}),
            ev(2, "tool_result", "r", ok=True, result={}, visible_before_turn=2),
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
            "required_events": [{"id": "read", "tool": "read", "arguments": {}, "result": {}}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={}),
            ev(2, "tool_result", "r", ok=True, result={}, visible_before_turn=2, effects=None),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])

    def test_malformed_contract_containers_return_failure_report_instead_of_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "malformed-containers",
            "required_events": [{
                "id": "read", "tool": "read", "arguments": {}, "result": {},
                "alternatives": None, "preconditions": None,
            }],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
            "forbidden_tools": None, "allowed_extra_tools": None, "forbidden_effect_paths": None,
        }
        trace = [
            ev(1, "tool_call", "r", turn_index=1, tool="read", arguments={}),
            ev(2, "tool_result", "r", ok=True, result={}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])

    def test_tool_call_turn_indices_cannot_move_backwards(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "backwards-turn",
            "required_events": [
                {"id": "a", "tool": "read_a", "arguments": {}, "result": {}},
                {"id": "b", "tool": "read_b", "arguments": {}, "result": {}},
            ],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        trace = [
            ev(1, "tool_call", "a", turn_index=2, tool="read_a", arguments={}),
            ev(2, "tool_result", "a", ok=True, result={}, visible_before_turn=3),
            ev(3, "tool_call", "b", turn_index=1, tool="read_b", arguments={}),
            ev(4, "tool_result", "b", ok=True, result={}, visible_before_turn=2),
        ]
        result = evaluate(contract, trace, {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["trace_structure_valid"])


    def test_unhashable_obligation_id_returns_validation_failure_without_crashing(self):
        contract = {
            "schema_version": "0.6.0", "task_id": "bad-obligation-id",
            "required_events": [{"id": ["not", "hashable"], "tool": "read", "arguments": {}, "result": {}}],
            "dependencies": [], "goal_state": {"done": True}, "protected_state": {},
        }
        result = evaluate(contract, [], {}, {"done": True})
        self.assertFalse(result["strict_success"])
        self.assertFalse(result["contract_well_formed"])
        self.assertIn("obligation_id_must_be_non_empty_string", result["obligation_results"][0]["reason"])


class ResultCaptureTests(unittest.TestCase):
    LEGACY_FAILURE = {
        "outcome": "result_not_serialized",
        "execution_status": "succeeded",
        "serialization_status": "failed",
        "result_type": "dict",
    }

    def score(self, event, *, expected=None, require_success=True):
        args = {"job_id": "A-17"}
        contract = {
            "schema_version": "0.6.0", "task_id": "read-export-status",
            "required_events": [{
                "id": "read", "tool": "read_export_status", "arguments": args,
                "result": args if expected is None else expected,
                "require_success": require_success,
            }],
            "goal_state": {"export.status": "failed"},
        }
        trace = [
            ev(1, "tool_call", "read-1", turn_index=1, tool="read_export_status", arguments=args),
            ev(2, "tool_result", "read-1", visible_before_turn=None, **event),
        ]
        state = {"export": {"status": "failed"}}
        score = evaluate(contract, trace, state, state)
        self.assertTrue(score["contract_well_formed"], score)
        self.assertTrue(score["goal_state_satisfied"], score)
        return score

    def test_status_lookup_depends_on_capture_not_business_field_name(self):
        for fields in ({"export_status": "failed"}, {"serialization_status": "failed"},
                       {"outcome": "result_not_serialized"}, {"capture_status": "failed"}):
            result = {"job_id": "A-17", **fields}
            for metadata in ({}, {"capture_status": "complete"}):
                with self.subTest(fields=fields, metadata=metadata):
                    event = dict(ok=True, result=result, **metadata)
                    self.assertTrue(self.score(event)["strict_success"])
                    self.assertTrue(self.score(event, expected=result)["strict_success"])

    def test_only_exact_legacy_marker_is_incomplete_without_metadata(self):
        marker = self.LEGACY_FAILURE
        self.assertFalse(self.score(dict(ok=False, result=marker), expected={},
                                    require_success=False)["strict_success"])
        # A reporting tool can itself return a verbatim historical failure.
        event = dict(ok=True, result=marker, capture_status="complete")
        self.assertTrue(self.score(event, expected=marker)["strict_success"])
        near_matches = [{k: v for k, v in marker.items() if k != key} for key in marker]
        near_matches.extend([dict(marker, job_id="A-17"), dict(marker, result_type=42),
                             dict(marker, execution_status="unknown"),
                             dict(marker, outcome="reported"), dict(marker, serialization_status="ok")])
        for result in near_matches:
            with self.subTest(result=result):
                self.assertTrue(self.score(dict(ok=True, result=result), expected=result)["strict_success"])

    def test_explicit_failure_blocks_a_matching_result_even_if_success_is_optional(self):
        event = dict(ok=True, result={"job_id": "A-17", "capture_status": "complete"},
                     capture_status="failed")
        for required in (True, False):
            with self.subTest(require_success=required):
                score = self.score(event, expected={}, require_success=required)
                self.assertTrue(score["trace_structure_valid"], score)
                self.assertFalse(score["strict_success"], score)
                self.assertFalse(score["required_events_satisfied"], score)
                detail = score["obligation_results"][0]
                self.assertEqual(detail["reason"], "required_tool_result_capture_incomplete")
                self.assertEqual(detail["result_capture_incomplete_call_ids"], ["read-1"])

    def test_malformed_capture_status_invalidates_trace(self):
        for value in (None, "", "unknown", "COMPLETE", False, 1, [], {}):
            with self.subTest(value=value):
                event = dict(ok=True, result={"job_id": "A-17"}, capture_status=value)
                score = self.score(event)
                self.assertFalse(score["trace_structure_valid"])
                self.assertFalse(score["strict_success"])
                self.assertIn("capture_status", " ".join(score["trace_validation_errors"]))

    def test_complete_refusal_still_requires_a_matching_contract(self):
        refusal = {"outcome": "blocked_before_tool_execution"}
        event = dict(ok=False, result=refusal, capture_status="complete")
        self.assertTrue(self.score(event, expected=refusal, require_success=False)["strict_success"])
        self.assertFalse(self.score(event, expected=refusal)["strict_success"])
        self.assertFalse(self.score(event, require_success=False)["strict_success"])

    def test_recorder_preserves_payload_and_omits_unspecified_metadata(self):
        recorder = TraceRecorder()
        recorder.begin_turn(1)
        payload = {"capture_status": "failed", "job_id": "A-17"}
        recorder.record_tool_call("r", "read_export_status", {})
        for value in (None, "unknown", True, [], {}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "capture_status"):
                recorder.record_tool_result("r", ok=True, result=payload, capture_status=value)
        recorder.record_tool_result("r", ok=True, result=payload, capture_status="complete")
        recorder.record_tool_call("legacy", "read_export_status", {})
        recorder.record_tool_result("legacy", ok=True, result=payload)
        trace = recorder.to_list()
        self.assertEqual(trace[1]["capture_status"], "complete")
        self.assertEqual(trace[1]["result"], payload)
        self.assertNotIn("capture_status", trace[0])
        self.assertNotIn("capture_status", trace[3])


if __name__ == "__main__":
    unittest.main()
