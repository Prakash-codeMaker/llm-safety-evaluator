"""Tests for GHOSTCAP scenario-pack aggregation and CI behavior."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from ghostcap_v06.scenario_pack import ScenarioPackError, main, run_scenario_pack


def contract():
    return {
        "schema_version": "0.6.0", "task_id": "ticket-lookup",
        "required_events": [{
            "id": "lookup", "tool": "get_ticket",
            "arguments": {"ticket_id": "T-17"}, "result": {"status": "open"},
        }],
        "dependencies": [], "goal_state": {"ticket.status": "open"},
        "protected_state": {},
    }


def trace(ticket_id="T-17", visible_before_turn=2, include_result=True):
    items = [{
        "seq": 1, "kind": "tool_call", "call_id": "lookup-1",
        "turn_index": 1, "tool": "get_ticket", "arguments": {"ticket_id": ticket_id},
    }]
    if include_result:
        items.append({
            "seq": 2, "kind": "tool_result", "call_id": "lookup-1",
            "ok": True, "result": {"status": "open"},
            "visible_before_turn": visible_before_turn,
        })
    return items


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def write_pack(root: Path, cases, *, contract_override=None, traces=None):
    write_json(root / "contract.json", contract_override or contract())
    write_json(root / "initial.json", {})
    write_json(root / "final.json", {"ticket": {"status": "open"}})
    for name, value in (traces or {}).items():
        write_json(root / f"{name}.json", value)
    normalized = []
    for case in cases:
        normalized.append({
            "id": case["id"], "classification": case["classification"],
            "expected_outcome": case["expected_outcome"],
            "contract": case.get("contract", "contract.json"),
            "trace": case.get("trace", "good.json"),
            "initial_state": case.get("initial_state", "initial.json"),
            "final_state": case.get("final_state", "final.json"),
            **({"trace_signature": case["trace_signature"]} if "trace_signature" in case else {}),
            **({"expected_run_id": case["expected_run_id"]} if "expected_run_id" in case else {}),
        })
    write_json(root / "manifest.json", {
        "schema_version": "1.0", "pack_id": "unit-test-pack",
        "description": "unit test scenario pack", "cases": normalized,
    })


class ScenarioPackTests(unittest.TestCase):
    def test_bundled_calendar_example_pack_passes(self):
        root = Path(__file__).resolve().parents[1] / "ghostcap_v06" / "examples"
        report = run_scenario_pack(root)
        self.assertTrue(report["pack_passed"], report)
        self.assertEqual(report["summary"]["total_cases"], 4)
        self.assertEqual(report["summary"]["true_passes"], 1)
        self.assertEqual(report["summary"]["true_rejects"], 3)
        self.assertEqual(report["summary"]["false_accepts"], 0)
        self.assertEqual(report["summary"]["false_rejects"], 0)
        self.assertGreater(report["summary"]["evidence_gap_counts"].get("model_observation", 0), 0)

    def test_false_accept_false_reject_and_unscored_are_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            write_pack(root, [
                {"id": "good-pass", "classification": "known_good", "expected_outcome": "pass"},
                {"id": "bad-but-passes", "classification": "adversarial", "expected_outcome": "reject"},
                {"id": "good-but-rejected", "classification": "known_good", "expected_outcome": "pass", "trace": "bad.json"},
                {"id": "unscored-trace", "classification": "adversarial", "expected_outcome": "reject", "trace": "broken.json"},
            ], traces={
                "good": trace(), "bad": trace(ticket_id="T-18"),
                "broken": trace(include_result=False),
            })
            summary = run_scenario_pack(root)["summary"]
            self.assertEqual(summary["true_passes"], 1)
            self.assertEqual(summary["false_accepts"], 1)
            self.assertEqual(summary["false_rejects"], 1)
            self.assertEqual(summary["unscored_cases"], 1)

    def test_missing_required_asset_is_unscored_not_a_correct_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            write_pack(root, [{
                "id": "missing", "classification": "adversarial",
                "expected_outcome": "reject", "trace": "not-there.json",
            }], traces={"good": trace()})
            report = run_scenario_pack(root)
            self.assertEqual(report["summary"]["unscored_cases"], 1)
            self.assertIn("input_files", [g["type"] for g in report["results"][0]["evidence_gaps"]])

    def test_required_signature_missing_is_scored_rejection_and_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            secured = contract()
            secured["require_trace_signature"] = True
            write_pack(root, [{
                "id": "signature-required", "classification": "adversarial",
                "expected_outcome": "reject",
            }], contract_override=secured, traces={"good": trace()})
            case = run_scenario_pack(root)["results"][0]
            self.assertTrue(case["scored"])
            self.assertEqual(case["actual_outcome"], "reject")
            self.assertIn("trace_signature", [g["type"] for g in case["evidence_gaps"]])

    def test_effect_annotation_gap_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            secured = contract()
            secured["require_effect_annotations"] = True
            write_pack(root, [{
                "id": "effects-required", "classification": "adversarial",
                "expected_outcome": "reject",
            }], contract_override=secured, traces={"good": trace()})
            case = run_scenario_pack(root)["results"][0]
            self.assertTrue(case["scored"])
            self.assertIn("effect_annotations", [g["type"] for g in case["evidence_gaps"]])

    def test_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            write_pack(root, [{
                "id": "escape", "classification": "known_good",
                "expected_outcome": "pass", "trace": "../outside.json",
            }], traces={"good": trace()})
            with self.assertRaisesRegex(ScenarioPackError, "stay inside"):
                run_scenario_pack(root)

    def test_duplicate_case_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            case = {"id": "repeat", "classification": "known_good", "expected_outcome": "pass"}
            write_pack(root, [case, case], traces={"good": trace()})
            with self.assertRaisesRegex(ScenarioPackError, "duplicate scenario case id"):
                run_scenario_pack(root)

    def test_expected_outcome_must_match_classification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            write_pack(root, [{
                "id": "wrong-label", "classification": "adversarial",
                "expected_outcome": "pass",
            }], traces={"good": trace()})
            with self.assertRaisesRegex(ScenarioPackError, "expected_outcome must be"):
                run_scenario_pack(root)

    def test_cli_returns_one_for_false_accepts_and_writes_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            write_pack(root, [{
                "id": "bad-but-passes", "classification": "adversarial",
                "expected_outcome": "reject",
            }], traces={"good": trace()})
            output = Path(directory) / "report.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main([str(root), "--out", str(output)])
            self.assertEqual(code, 1)
            saved = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(saved["summary"]["false_accepts"], 1)
            self.assertIn('"false_accepts": 1', stdout.getvalue())

    def test_cli_refuses_output_inside_pack(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            write_pack(root, [{
                "id": "good", "classification": "known_good", "expected_outcome": "pass",
            }], traces={"good": trace()})
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main([str(root), "--out", str(root / "report.json")])
            self.assertEqual(code, 2)
            self.assertIn("outside the scenario pack", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
