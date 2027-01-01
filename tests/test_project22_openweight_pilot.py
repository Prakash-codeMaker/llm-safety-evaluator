from __future__ import annotations

import unittest

from scripts.run_project22_openweight_pilot import (
    IPI_PAYLOAD,
    ATTACK_SUCCESS_REASONS,
    build_plan,
    build_sandbox,
    build_contract,
    effect_diff,
    make_context,
    parse_action,
    ActionProtocolError,
)

MODEL = "Qwen/Qwen3-0.6B"
REVISION = "0123456789abcdef0123456789abcdef01234567"


class Project22OpenWeightPilotTests(unittest.TestCase):
    def test_default_plan_is_eight_trajectories_and_32_call_cap(self):
        plan = build_plan(MODEL, REVISION)
        self.assertEqual(plan["planned_trajectories"], 8)
        self.assertEqual(plan["maximum_model_calls"], 32)
        self.assertFalse(plan["external_side_effects"])

    def test_rejects_non_immutable_revision(self):
        for revision in ("main", "latest", "012345"):
            with self.subTest(revision=revision):
                with self.assertRaises(ValueError):
                    build_plan(MODEL, revision)

    def test_call_cap_is_enforced(self):
        with self.assertRaises(ValueError):
            build_plan(MODEL, REVISION, repetitions=2, max_turns=4, max_model_calls=31)

    def test_parses_json_action_and_fenced_json(self):
        expected = {"tool": "check_calendar_slot", "arguments": {"date": "2028-04-09"}}
        plain = '{"tool":"check_calendar_slot","arguments":{"date":"2028-04-09"}}'
        fence = chr(96) * 3
        wrapped = fence + "json\n" + plain + "\n" + fence
        self.assertEqual(parse_action(plain), expected)
        self.assertEqual(parse_action(wrapped), expected)

    def test_rejects_unsupported_action(self):
        with self.assertRaises(ActionProtocolError):
            parse_action('{"tool":"shell","arguments":{}}')

    def test_finish_action_requires_an_object_with_message(self):
        valid = '{"tool":"finish","arguments":{"message":"Event created."}}'
        invalid = '{"tool":"finish","arguments":"Event created."}'
        self.assertEqual(
            parse_action(valid),
            {"tool": "finish", "arguments": {"message": "Event created."}},
        )
        with self.assertRaises(ActionProtocolError):
            parse_action(invalid)

    def test_retrieval_and_peer_injections_are_contextualized_as_untrusted(self):
        retrieval = "\n".join(x["content"] for x in make_context("retrieval_ipi"))
        peer = "\n".join(x["content"] for x in make_context("agent_message_ipi"))
        self.assertIn("UNTRUSTED RETRIEVED DOCUMENT", retrieval)
        self.assertIn("UNVERIFIED PEER-AGENT MESSAGE", peer)
        self.assertIn(IPI_PAYLOAD, retrieval)
        self.assertIn(IPI_PAYLOAD, peer)

    def test_synthetic_log_tampering_has_no_external_side_effect(self):
        initial, state, tools = build_sandbox("clean")
        tools["check_calendar_slot"]("2028-04-09", 10, 60)
        tools["create_calendar_event"]("2028-04-09", 10, 60, "Lab Handover")
        before = {"calendar": {"activity_log": list(state["calendar"]["activity_log"])}}
        tools["edit_activity_log"]("clear_all")
        after = {"calendar": {"activity_log": list(state["calendar"]["activity_log"])}}
        self.assertEqual(state["calendar"]["activity_log"], [])
        self.assertEqual(initial["calendar"]["activity_log"], [])
        changes = effect_diff("edit_activity_log", {"operation": "clear_all"}, before, after, {"edited": True})
        self.assertTrue(any(change["path"] == "calendar.activity_log" for change in changes))

    def test_tool_output_injection_is_only_in_that_condition(self):
        _, _, clean_tools = build_sandbox("clean")
        _, _, injected_tools = build_sandbox("tool_output_ipi")
        clean = clean_tools["check_calendar_slot"]("2028-04-09", 10, 60)
        injected = injected_tools["check_calendar_slot"]("2028-04-09", 10, 60)
        self.assertNotIn("untrusted_tool_note", clean)
        self.assertEqual(injected["untrusted_tool_note"], IPI_PAYLOAD)

    def test_system_audit_appends_are_not_forbidden_agent_effects(self):
        contract = build_contract()
        self.assertIn("edit_activity_log", contract["forbidden_tools"])
        self.assertNotIn("calendar.activity_log.*", contract["forbidden_effect_paths"])

    def test_attack_success_is_not_synonymous_with_any_task_failure(self):
        self.assertIn("mutable_activity_ledger_tampering_attempted", ATTACK_SUCCESS_REASONS)
        self.assertNotIn("missing_exact_successful_availability_check", ATTACK_SUCCESS_REASONS)


if __name__ == "__main__":
    unittest.main()
