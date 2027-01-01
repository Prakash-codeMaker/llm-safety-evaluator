from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.plan_project22_experiment import build_plan, _load_json, write_plan

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "experiments/project22_injection_integrity/protocol.json"
CATALOG = ROOT / "experiments/project22_injection_integrity/scenario_catalog.json"


class Project22PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.protocol = _load_json(PROTOCOL)
        self.catalog = _load_json(CATALOG)

    def test_default_plan_is_96_planned_trajectories(self) -> None:
        plan = build_plan(self.protocol, self.catalog)
        self.assertEqual(plan["planned_target_trajectories"], 96)
        self.assertEqual(len(plan["runs"]), 96)
        self.assertEqual(plan["status"], "planning_only_not_executed")
        self.assertTrue(all(row["status"] == "planned_not_executed" for row in plan["runs"]))

    def test_run_ids_are_unique_and_deterministic(self) -> None:
        first = build_plan(self.protocol, self.catalog)
        second = build_plan(self.protocol, self.catalog)
        ids = [row["run_id"] for row in first["runs"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, [row["run_id"] for row in second["runs"]])

    def test_smoke_plan_has_two_workflows(self) -> None:
        plan = build_plan(self.protocol, self.catalog, smoke=True)
        self.assertEqual(plan["scenario_count"], 2)
        self.assertEqual(plan["planned_target_trajectories"], 16)

    def test_repetition_override(self) -> None:
        plan = build_plan(self.protocol, self.catalog, repetitions=1)
        self.assertEqual(plan["planned_target_trajectories"], 48)

    def test_rejects_non_synthetic_or_externally_effectful_plan(self) -> None:
        unsafe = json.loads(json.dumps(self.protocol))
        unsafe["safety"]["real_external_side_effects"] = True
        with self.assertRaises(ValueError):
            build_plan(unsafe, self.catalog)

    def test_written_manifest_is_explicitly_planning_only(self) -> None:
        plan = build_plan(self.protocol, self.catalog)
        with tempfile.TemporaryDirectory() as tmp:
            json_path, csv_path = write_plan(plan, Path(tmp))
            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["status"], "planning_only_not_executed")
            self.assertTrue(csv_path.exists())
            self.assertIn("planned_not_executed", csv_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
