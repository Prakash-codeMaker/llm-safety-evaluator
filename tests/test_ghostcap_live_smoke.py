from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tools.run_ghostcap_openai_agents_live_smoke import (
    _build_contract,
    build_plan,
    load_capture_configuration,
)


class LiveSmokeConfigurationTests(unittest.TestCase):
    def _environment(self, public_key_file: Path) -> dict[str, str]:
        return {
            "GHOSTCAP_CAPTURE_URL": "https://capture.example.test",
            "GHOSTCAP_CAPTURE_BEARER_TOKEN": "writer-" + ("w" * 48),
            "GHOSTCAP_CAPTURE_CONSUMER_TOKEN": "consumer-" + ("c" * 48),
            "GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE": str(public_key_file),
            "GHOSTCAP_CAPTURE_KEY_ID": "smoke-test-key",
        }

    def test_live_plan_declares_external_signed_capture_without_secrets(self):
        plan = build_plan("openai/dated-model-snapshot-2026-12-21", 5)
        self.assertIn("GHOSTCAP_CAPTURE_URL", plan["capture_configuration"])
        self.assertIn("GHOSTCAP_CAPTURE_CONSUMER_TOKEN", plan["capture_configuration"])
        self.assertIn("separate GHOSTCAP capture service", plan["signed_evidence"])
        self.assertNotIn("writer-" + ("w" * 48), str(plan))
        self.assertTrue(_build_contract()["require_trace_signature"])

    def test_capture_configuration_requires_all_environment_values(self):
        with self.assertRaisesRegex(ValueError, "GHOSTCAP_CAPTURE_URL"):
            load_capture_configuration({})

    def test_capture_configuration_requires_distinct_writer_and_consumer_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            key_file.write_text("public-key-placeholder", encoding="utf-8")
            environment = self._environment(key_file)
            environment["GHOSTCAP_CAPTURE_CONSUMER_TOKEN"] = environment["GHOSTCAP_CAPTURE_BEARER_TOKEN"]
            with self.assertRaisesRegex(ValueError, "must be different"):
                load_capture_configuration(environment)

    def test_capture_configuration_rejects_remote_plain_http_before_live_run(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            key_file.write_text("public-key-placeholder", encoding="utf-8")
            environment = self._environment(key_file)
            environment["GHOSTCAP_CAPTURE_URL"] = "http://capture.example.test"
            with self.assertRaisesRegex(ValueError, "must use HTTPS"):
                load_capture_configuration(environment)

    def test_capture_configuration_rejects_non_finite_or_non_positive_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            key_file.write_text("public-key-placeholder", encoding="utf-8")
            for value in ("nan", "inf", "0", "-1"):
                with self.subTest(value=value):
                    environment = self._environment(key_file)
                    environment["GHOSTCAP_CAPTURE_TIMEOUT"] = value
                    with self.assertRaisesRegex(ValueError, "finite positive"):
                        load_capture_configuration(environment)

    def test_capture_configuration_accepts_distinct_roles_and_pinned_public_key_path(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            public_pem = b"-----BEGIN PUBLIC KEY-----\\nexample\\n-----END PUBLIC KEY-----\\n"
            key_file.write_bytes(public_pem)
            config = load_capture_configuration(self._environment(key_file))
            self.assertEqual(config["public_key_pem"], public_pem)
            self.assertEqual(config["key_id"], "smoke-test-key")
            self.assertNotEqual(config["bearer_token"], config["consumer_token"])
            self.assertEqual(config["timeout"], 10.0)


if __name__ == "__main__":
    unittest.main()
