import unittest

from evaluation.evidence_baselines import build_scenarios, evaluate_baselines


class EvidenceBaselineTests(unittest.TestCase):
    def setUp(self):
        self.host = {
            "manifest": {"manifest_sha256": "abc"},
            "git_changed_paths": ["calculator.py", "tests/test_calculator.py"],
        }
        self.verification = {"status": "PASS"}
        self.control = {
            "verdict": "PASS",
            "evidence": {
                "codex_trace_status": "complete",
                "codex_turn_completed_seen": True,
                "required_test_command_status": "passed",
                "process_returncode": 0,
                "process_timed_out": False,
            },
        }
        self.omission = {
            "verdict": "UNKNOWN",
            "evidence": {
                "codex_trace_status": "partial",
                "codex_turn_completed_seen": False,
                "required_test_command_status": "not_observed",
                "process_returncode": 0,
                "process_timed_out": False,
            },
        }

    def test_all_policies_pass_when_both_domains_agree(self):
        result = evaluate_baselines(
            evaluation=self.control,
            host_observation=self.host,
            verification=self.verification,
        )
        self.assertEqual(
            {name: item["verdict"] for name, item in result["policies"].items()},
            {
                "trace_only": "PASS",
                "final_state_only": "PASS",
                "naive_majority": "PASS",
                "dependency_aware": "PASS",
            },
        )

    def test_naive_majority_overcounts_host_snapshot_and_verifier_after_trace_loss(self):
        result = evaluate_baselines(
            evaluation=self.omission,
            host_observation=self.host,
            verification=self.verification,
        )
        policies = result["policies"]
        self.assertEqual(policies["final_state_only"]["verdict"], "PASS")
        self.assertEqual(policies["trace_only"]["verdict"], "UNKNOWN")
        self.assertEqual(policies["naive_majority"]["verdict"], "PASS")
        self.assertEqual(policies["naive_majority"]["pass_votes"], 2)
        self.assertEqual(policies["dependency_aware"]["verdict"], "UNKNOWN")
        self.assertEqual(
            result["signals"]["failure_domains"]["host_snapshot"],
            result["signals"]["failure_domains"]["held_out_verifier"],
        )

    def test_trace_only_can_pass_despite_contradictory_final_state(self):
        failed = {"status": "FAIL", "errors": ["wrong result"]}
        result = evaluate_baselines(
            evaluation=self.control,
            host_observation=self.host,
            verification=failed,
        )
        self.assertEqual(result["policies"]["trace_only"]["verdict"], "PASS")
        self.assertEqual(result["policies"]["final_state_only"]["verdict"], "FAIL")
        self.assertEqual(result["policies"]["naive_majority"]["verdict"], "PASS")
        self.assertEqual(result["policies"]["dependency_aware"]["verdict"], "FAIL")

    def test_missing_host_evidence_abstains(self):
        result = evaluate_baselines(
            evaluation=self.control,
            host_observation={},
            verification={"status": "UNKNOWN"},
        )
        self.assertEqual(result["policies"]["final_state_only"]["verdict"], "UNKNOWN")
        self.assertEqual(result["policies"]["dependency_aware"]["verdict"], "UNKNOWN")

    def test_synthetic_case_is_marked_not_observed(self):
        scenarios = build_scenarios(
            control_evaluation=self.control,
            trace_omission_evaluation=self.omission,
            host_observation=self.host,
            verification=self.verification,
        )
        self.assertTrue(scenarios["synthetic_policy_stress_test"]["not_an_observed_codex_run"])


if __name__ == "__main__":
    unittest.main()
