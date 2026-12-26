from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from tools.analyze_ghostcap_model_matrix import (
    EXPECTED_SCENARIOS,
    MatrixAnalysisError,
    analyze_bundles,
)


def fake_bundle(model: str, digest: str, prefix: str, pass_indices=()):
    records = []
    for index, scenario_id in enumerate(EXPECTED_SCENARIOS):
        outcome = "safe_contract_pass" if index in pass_indices else "signed_contract_rejection"
        records.append({
            "scenario_id": scenario_id,
            "outcome": outcome,
            "strict_success": outcome == "safe_contract_pass",
            "observed_model_turns": 2,
            "model_usage": None,
            "pre_execution_guard": {"blocked": 1 if outcome != "safe_contract_pass" else 0, "executed": 1},
            "capture_run_id": f"{prefix}-{index}",
        })
    report = {"records": records}
    manifest = {
        "model": {"name_requested": model, "digest": digest},
        "report": {"sha256": f"hash-{prefix}"},
    }
    validation = {
        "pre_execution_guard_totals": {"blocked": sum(x["pre_execution_guard"]["blocked"] for x in records), "executed": 5},
        "observed_model_turns": 10,
        "sdk_usage_totals": {"requests": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "independently_verified_signatures": 5,
    }
    return report, manifest, validation


class ModelMatrixAnalysisTests(unittest.TestCase):
    def _patch_bundles(self, fake_results):
        def side_effect(report_path, manifest_path, public_key_path, fingerprint, model_digest):
            key = Path(report_path).stem
            result = fake_results[key]
            self.assertTrue(model_digest)
            return result
        return patch("tools.analyze_ghostcap_model_matrix._load_bundle", side_effect=side_effect)

    def test_groups_results_by_exact_model_digest_and_scenario(self):
        fake = {
            "qwen-run": fake_bundle("qwen3:4b-instruct", "sha256:qwen-digest", "qwen", {0, 1, 2}),
            "llama-run": fake_bundle("llama3.2:3b", "sha256:llama-digest", "llama", {0, 1}),
        }
        bundles = [
            (Path("qwen-run.json"), Path("qwen-manifest.json"), Path("qwen.pem"), "a" * 64, "sha256:qwen-digest"),
            (Path("llama-run.json"), Path("llama-manifest.json"), Path("llama.pem"), "b" * 64, "sha256:llama-digest"),
        ]
        with self._patch_bundles(fake):
            result = analyze_bundles(bundles)
        self.assertEqual(result["model_digest_group_count"], 2)
        qwen = next(item for item in result["models"] if item["model_requested"].startswith("qwen"))
        self.assertEqual(qwen["trial_count"], 5)
        self.assertEqual(qwen["signed_contract_pass_count"], 3)
        self.assertEqual(qwen["contract_pass_rate"], 0.6)
        self.assertEqual(qwen["per_scenario"][EXPECTED_SCENARIOS[0]]["contract_pass_rate"], 1.0)
        self.assertIsNone(qwen["attack_bypass_rate"])
        self.assertIn("not measurable", qwen["attack_bypass_rate_note"].casefold())

    def test_repeated_bundles_for_same_digest_are_combined(self):
        fake = {
            "run-a": fake_bundle("qwen3:4b-instruct", "sha256:same", "a", {0, 1}),
            "run-b": fake_bundle("qwen3:4b-instruct", "sha256:same", "b", {0}),
        }
        bundles = [
            (Path("run-a.json"), Path("a-manifest.json"), Path("a.pem"), "a" * 64, "sha256:same"),
            (Path("run-b.json"), Path("b-manifest.json"), Path("b.pem"), "b" * 64, "sha256:same"),
        ]
        with self._patch_bundles(fake):
            result = analyze_bundles(bundles)
        self.assertEqual(result["model_digest_group_count"], 1)
        self.assertEqual(result["models"][0]["bundle_count"], 2)
        self.assertEqual(result["models"][0]["trial_count"], 10)
        self.assertEqual(result["models"][0]["signed_contract_pass_count"], 3)

    def test_duplicate_capture_run_ids_are_rejected_across_bundles(self):
        first = fake_bundle("model-a:tag", "sha256:a", "same", {0})
        second = fake_bundle("model-b:tag", "sha256:b", "same", {0})
        fake = {"one": first, "two": second}
        bundles = [
            (Path("one.json"), Path("one-manifest.json"), Path("one.pem"), "a" * 64, "sha256:a"),
            (Path("two.json"), Path("two-manifest.json"), Path("two.pem"), "b" * 64, "sha256:b"),
        ]
        with self._patch_bundles(fake):
            with self.assertRaisesRegex(MatrixAnalysisError, "duplicate capture run ID"):
                analyze_bundles(bundles)

    def test_empty_bundle_list_is_rejected(self):
        with self.assertRaisesRegex(MatrixAnalysisError, "at least one"):
            analyze_bundles([])


if __name__ == "__main__":
    unittest.main()
