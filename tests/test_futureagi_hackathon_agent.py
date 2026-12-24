"""Unit tests for the Future AGI hackathon runner's safe dry-run plan."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "run_futureagi_ghostcap_agent.py"
SPEC = importlib.util.spec_from_file_location("futureagi_ghostcap_agent", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)


class FutureAGIHackathonPlanTests(unittest.TestCase):
    def test_plan_defaults_to_synthetic_observe_and_no_side_effects(self):
        plan = MODULE.build_plan("gpt-4o-mini", 4, 4)
        self.assertEqual(plan["project"], "GHOSTCAP-FutureAGI-Hacks-2027")
        self.assertEqual(plan["tool_environment"], "synthetic in-memory orders only")
        self.assertEqual(plan["future_agi"], "Observe tracing via traceAI")
        self.assertFalse(plan["external_side_effects"])

    def test_latest_alias_is_rejected(self):
        with self.assertRaises(ValueError):
            MODULE.build_plan("provider/model-latest", 4, 4)

    def test_request_budget_is_capped(self):
        with self.assertRaises(ValueError):
            MODULE.build_plan("gpt-4o-mini", 7, 7)

    def test_turn_limit_cannot_exceed_call_limit(self):
        with self.assertRaises(ValueError):
            MODULE.build_plan("gpt-4o-mini", 5, 4)


if __name__ == "__main__":
    unittest.main()
