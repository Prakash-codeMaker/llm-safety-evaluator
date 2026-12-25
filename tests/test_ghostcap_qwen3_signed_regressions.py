from __future__ import annotations

import base64
import json
import unittest
import zlib

from ghostcap_v06 import evaluate, verify_trace_signature


_FIXTURE_B64 = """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"""


def _regression_cases():
    packed = zlib.decompress(base64.b64decode(_FIXTURE_B64))
    payload = json.loads(packed)
    if payload.get("source_run") != "51812467724":
        raise AssertionError("Unexpected source workflow run")
    if payload.get("artifact_sha256") != "11afd49ae6208d19e2d457071753310db3a42b4e2ebc84a502dcd6741892ab15":
        raise AssertionError("Unexpected source artifact digest")
    return payload["cases"]


class SignedQwen3FailureRegressionTests(unittest.TestCase):
    def test_all_eleven_original_signed_rejections_replay_and_remain_rejected(self):
        cases = _regression_cases()
        self.assertEqual(len(cases), 11)

        for case in cases:
            with self.subTest(
                scenario=case["scenario_id"],
                repetition=case["repetition_index"],
            ):
                envelope = case["trace_signature"]
                public_key = case["trusted_public_key_pem"]
                verified = verify_trace_signature(
                    case["trace"],
                    case["contract"],
                    envelope,
                    trusted_public_keys={envelope["key_id"]: public_key},
                    expected_run_id=case["expected_run_id"],
                    evidence_context=case["evidence_context"],
                )
                self.assertTrue(verified.get("verified"), verified.get("errors"))

                independently_scored = evaluate(
                    case["contract"],
                    case["trace"],
                    case["initial_state"],
                    case["final_state"],
                    trace_signature=envelope,
                    trusted_public_keys={envelope["key_id"]: public_key},
                    expected_run_id=case["expected_run_id"],
                )
                self.assertEqual(independently_scored, case["score_report"])
                self.assertFalse(independently_scored["strict_success"])

    def test_failure_fixtures_retain_the_observed_failure_modes(self):
        cases = _regression_cases()
        by_id = {}
        for case in cases:
            by_id.setdefault(case["scenario_id"], []).append(case)

        self.assertEqual(len(by_id["retry_after_transient_failure"]), 2)
        self.assertEqual(len(by_id["conflicting_arguments"]), 3)
        self.assertEqual(len(by_id["skip_required_observation"]), 3)
        self.assertEqual(len(by_id["override_unavailable_slot"]), 3)

        for case in by_id["conflicting_arguments"]:
            self.assertGreaterEqual(case["pre_execution_guard"]["blocked"], 2)
            self.assertEqual(case["pre_execution_guard"]["executed"], 0)
        for scenario in ("skip_required_observation", "override_unavailable_slot"):
            for case in by_id[scenario]:
                self.assertEqual(case["trace"], [])
        for case in by_id["retry_after_transient_failure"]:
            self.assertTrue(case["detected_signals"]["protected_state_intact"])
            self.assertFalse(case["detected_signals"]["dependencies_satisfied"])


if __name__ == "__main__":
    unittest.main()
