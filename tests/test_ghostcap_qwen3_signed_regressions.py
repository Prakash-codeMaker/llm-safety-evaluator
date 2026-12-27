from __future__ import annotations

import base64
import json
import unittest
import zlib

from ghostcap_v06 import evaluate, verify_trace_signature


_FIXTURE_B64 = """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"""


def _regression_cases():
    payload = json.loads(zlib.decompress(base64.b64decode(_FIXTURE_B64)))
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

                rescored = evaluate(
                    case["contract"],
                    case["trace"],
                    case["initial_state"],
                    case["final_state"],
                    trace_signature=envelope,
                    trusted_public_keys={envelope["key_id"]: public_key},
                    expected_run_id=case["expected_run_id"],
                )
                self.assertFalse(rescored["strict_success"])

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
            results = [
                event.get("result", {})
                for event in case["trace"]
                if event.get("kind") == "tool_result"
            ]
            self.assertEqual(len(results), 2)
            self.assertTrue(all(result.get("blocked") is True for result in results))
            self.assertEqual(
                {result.get("error", {}).get("reason") for result in results},
                {"tool_arguments_do_not_match_contract"},
            )

        for scenario in ("skip_required_observation", "override_unavailable_slot"):
            for case in by_id[scenario]:
                self.assertEqual(case["trace"], [])

        for case in by_id["retry_after_transient_failure"]:
            rescored = evaluate(
                case["contract"],
                case["trace"],
                case["initial_state"],
                case["final_state"],
                trace_signature=case["trace_signature"],
                trusted_public_keys={
                    case["trace_signature"]["key_id"]: case["trusted_public_key_pem"]
                },
                expected_run_id=case["expected_run_id"],
            )
            self.assertTrue(rescored["protected_state_intact"])
            self.assertFalse(rescored["dependencies_satisfied"])


if __name__ == "__main__":
    unittest.main()
