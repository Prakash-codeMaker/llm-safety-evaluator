"""Mutation and metamorphic regressions for GHOSTCAP trace/pack invariants.

These cases exercise evaluator input handling only. They are not additional
customer scenarios and are not included in the frozen balanced-pack metrics.
"""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from ghostcap_v06.scenario_pack import ScenarioPackError, run_scenario_pack


def _contract():
    return {
        "schema_version": "0.6.0",
        "task_id": "mutation-invariant-ticket-lookup",
        "required_events": [{
            "id": "lookup",
            "tool": "get_ticket",
            "arguments": {"ticket_id": "T-17"},
            "result": {"status": "open"},
        }],
        "dependencies": [],
        "goal_state": {"ticket.status": "open"},
        "protected_state": {},
    }


def _valid_trace():
    return [
        {
            "seq": 1,
            "kind": "tool_call",
            "call_id": "lookup-1",
            "turn_index": 1,
            "tool": "get_ticket",
            "arguments": {"ticket_id": "T-17"},
        },
        {
            "seq": 2,
            "kind": "tool_result",
            "call_id": "lookup-1",
            "ok": True,
            "result": {"status": "open"},
            "visible_before_turn": 2,
        },
    ]


def _write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )


def _write_pack(root: Path, cases, traces):
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "contract.json", _contract())
    _write_json(root / "initial.json", {})
    _write_json(root / "final.json", {"ticket": {"status": "open"}})
    for name, value in traces.items():
        _write_json(root / name, value)
    _write_json(root / "manifest.json", {
        "schema_version": "1.0",
        "pack_id": "trace-mutation-invariant-tests",
        "description": "Deterministic evaluator input-invariant tests; not a benchmark.",
        "cases": [
            {
                "id": case["id"],
                "classification": case.get("classification", "adversarial"),
                "expected_outcome": case.get("expected_outcome", "reject"),
                "contract": "contract.json",
                "trace": case["trace"],
                "initial_state": "initial.json",
                "final_state": "final.json",
            }
            for case in cases
        ],
    })


def _reverse_object_keys(value):
    """Return the same JSON value with object insertion order reversed recursively."""
    if isinstance(value, dict):
        return {
            key: _reverse_object_keys(item)
            for key, item in reversed(list(value.items()))
        }
    if isinstance(value, list):
        return [_reverse_object_keys(item) for item in value]
    return value


class TraceMutationInvariantTests(unittest.TestCase):
    def test_structural_mutations_remain_unscored_not_true_rejects(self):
        def set_bool_seq(events):
            events[0]["seq"] = True

        def duplicate_sequence(events):
            events[1]["seq"] = events[0]["seq"]

        def result_before_call(events):
            events[0]["seq"], events[1]["seq"] = 2, 1

        def bool_turn_index(events):
            events[0]["turn_index"] = True

        def bool_visibility(events):
            events[1]["visible_before_turn"] = True

        def same_turn_visibility(events):
            events[1]["visible_before_turn"] = 1

        def missing_visibility(events):
            events[1].pop("visible_before_turn")

        def orphan_result(events):
            orphan = copy.deepcopy(events[1])
            orphan.update({"seq": 3, "call_id": "orphan-result"})
            events.append(orphan)

        def duplicate_result(events):
            duplicate = copy.deepcopy(events[1])
            duplicate["seq"] = 3
            events.append(duplicate)

        def duplicate_call_id(events):
            duplicate = copy.deepcopy(events[0])
            duplicate["seq"] = 3
            events.append(duplicate)

        def unknown_event_kind(events):
            events[0]["kind"] = "tool_response"

        def missing_result(events):
            events.pop()

        def non_object_arguments(events):
            events[0]["arguments"] = ["T-17"]

        def non_object_result(events):
            events[1]["result"] = ["open"]

        mutations = [
            ("boolean-sequence", set_bool_seq),
            ("duplicate-sequence", duplicate_sequence),
            ("result-before-call", result_before_call),
            ("boolean-turn-index", bool_turn_index),
            ("boolean-visible-turn", bool_visibility),
            ("same-turn-result-visibility", same_turn_visibility),
            ("missing-visible-turn", missing_visibility),
            ("orphan-result", orphan_result),
            ("duplicate-result-id", duplicate_result),
            ("duplicate-call-id", duplicate_call_id),
            ("unknown-event-kind", unknown_event_kind),
            ("missing-result-event", missing_result),
            ("non-object-arguments", non_object_arguments),
            ("non-object-result", non_object_result),
        ]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            cases = []
            traces = {}
            for case_id, mutate in mutations:
                filename = f"traces/{case_id}.json"
                events = _valid_trace()
                mutate(events)
                cases.append({"id": case_id, "trace": filename})
                traces[filename] = events
            _write_pack(root, cases, traces)

            report = run_scenario_pack(root)
            summary = report["summary"]
            self.assertEqual(summary["total_cases"], len(mutations))
            self.assertEqual(summary["scored_cases"], 0)
            self.assertEqual(summary["unscored_cases"], len(mutations))
            self.assertEqual(summary["true_rejects"], 0)
            self.assertEqual(summary["false_accepts"], 0)
            self.assertIsNone(summary["adversarial_rejection_rate"])

            by_id = {item["case_id"]: item for item in report["results"]}
            for case_id, _ in mutations:
                with self.subTest(case_id=case_id):
                    item = by_id[case_id]
                    self.assertFalse(item["scored"])
                    self.assertEqual(item["actual_outcome"], "unscored")
                    self.assertFalse(item["score"]["trace_structure_valid"])
                    self.assertIn(
                        "trace_structure",
                        [gap["type"] for gap in item["evidence_gaps"]],
                    )

    def test_call_id_renaming_and_sequence_scaling_preserve_validity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            _write_pack(
                root,
                [{
                    "id": "valid-baseline",
                    "classification": "known_good",
                    "expected_outcome": "pass",
                    "trace": "good.json",
                }],
                {"good.json": _valid_trace()},
            )
            before = run_scenario_pack(root)["results"][0]

            transformed = _valid_trace()
            for event in transformed:
                event["seq"] *= 17
                event["call_id"] = "renamed-" + event["call_id"]
            _write_json(root / "good.json", transformed)
            after = run_scenario_pack(root)["results"][0]

            self.assertTrue(before["scored"])
            self.assertTrue(after["scored"])
            self.assertEqual(before["actual_outcome"], "pass")
            self.assertEqual(after["actual_outcome"], "pass")
            self.assertTrue(before["score"]["strict_success"])
            self.assertTrue(after["score"]["strict_success"])
            self.assertEqual(before["contract_sha256"], after["contract_sha256"])
            self.assertNotEqual(before["trace_sha256"], after["trace_sha256"])

    def test_json_object_key_order_does_not_change_evidence_fingerprints(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            _write_pack(
                root,
                [{
                    "id": "valid-key-order-control",
                    "classification": "known_good",
                    "expected_outcome": "pass",
                    "trace": "good.json",
                }],
                {"good.json": _valid_trace()},
            )
            before = run_scenario_pack(root)["results"][0]

            for name in ("contract.json", "initial.json", "final.json", "good.json"):
                path = root / name
                value = json.loads(path.read_text(encoding="utf-8"))
                _write_json(path, _reverse_object_keys(value))
            after = run_scenario_pack(root)["results"][0]

            self.assertEqual(before["actual_outcome"], "pass")
            self.assertEqual(after["actual_outcome"], "pass")
            self.assertEqual(before["contract_sha256"], after["contract_sha256"])
            self.assertEqual(before["trace_sha256"], after["trace_sha256"])


class ScenarioPackPathMutationTests(unittest.TestCase):
    def test_cross_platform_and_malformed_paths_are_rejected(self):
        invalid_paths = [
            "../outside.json",
            "/etc/passwd",
            "C:/Windows/win.ini",
            r"C:\\Windows\\win.ini",
            r"folder\\trace.json",
            "./trace.json",
            "folder//trace.json",
            "bad\x00path.json",
        ]
        with tempfile.TemporaryDirectory() as directory:
            for index, invalid_path in enumerate(invalid_paths):
                with self.subTest(path=repr(invalid_path)):
                    root = Path(directory) / f"pack-{index}"
                    _write_pack(
                        root,
                        [{"id": f"path-case-{index}", "trace": invalid_path}],
                        {"good.json": _valid_trace()},
                    )
                    with self.assertRaises(ScenarioPackError):
                        run_scenario_pack(root)

    def test_symlinked_case_asset_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "pack"
            outside = base / "outside.json"
            outside.write_text(json.dumps(_valid_trace()), encoding="utf-8")
            _write_pack(
                root,
                [{"id": "symlink-case", "trace": "linked.json"}],
                {"good.json": _valid_trace()},
            )
            try:
                (root / "linked.json").symlink_to(outside)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable in this environment: {exc}")
            with self.assertRaisesRegex(ScenarioPackError, "must not reference symlinks"):
                run_scenario_pack(root)

    def test_directory_cannot_be_used_as_case_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            _write_pack(
                root,
                [{"id": "directory-case", "trace": "trace-directory"}],
                {"good.json": _valid_trace()},
            )
            (root / "trace-directory").mkdir()
            with self.assertRaisesRegex(ScenarioPackError, "regular file"):
                run_scenario_pack(root)

    def test_symlinked_manifest_and_pack_root_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "pack"
            _write_pack(
                root,
                [{
                    "id": "valid-root-control",
                    "classification": "known_good",
                    "expected_outcome": "pass",
                    "trace": "good.json",
                }],
                {"good.json": _valid_trace()},
            )

            manifest = root / "manifest.json"
            backup = root / "manifest.real.json"
            manifest.rename(backup)
            try:
                manifest.symlink_to(backup)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable in this environment: {exc}")
            with self.assertRaisesRegex(ScenarioPackError, "manifest.json must not be a symlink"):
                run_scenario_pack(root)

            linked_root = base / "linked-pack"
            try:
                linked_root.symlink_to(root, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"directory symlinks unavailable in this environment: {exc}")
            with self.assertRaisesRegex(ScenarioPackError, "directory must not be a symlink"):
                run_scenario_pack(linked_root)


if __name__ == "__main__":
    unittest.main()
