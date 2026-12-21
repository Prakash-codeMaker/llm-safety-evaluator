from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.run_ghostcap_openai_agents_live_smoke import (
    _build_contract,
    build_plan,
    load_capture_configuration,
)


class LiveSmokeConfigurationTests(unittest.TestCase):
    def _write_public_key(self, path: Path) -> bytes:
        private_key = Ed25519PrivateKey.generate()
        public_pem = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        path.write_bytes(public_pem)
        return public_pem

    def _environment(self, public_key_file: Path) -> dict[str, str]:
        return {
            "GHOSTCAP_CAPTURE_URL": "https://capture.example.test",
            "GHOSTCAP_CAPTURE_BEARER_TOKEN": "writer-" + ("w" * 48),
            "GHOSTCAP_CAPTURE_CONSUMER_TOKEN": "consumer-" + ("c" * 48),
            "GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE": str(public_key_file),
            "GHOSTCAP_CAPTURE_KEY_ID": "smoke-test-key",
        }

    def test_live_plan_declares_external_signed_capture_without_secrets(self):
        plan = build_plan("gpt-6-luna", 5)
        self.assertIn("GHOSTCAP_CAPTURE_URL", plan["capture_configuration"])
        self.assertIn("GHOSTCAP_CAPTURE_CONSUMER_TOKEN", plan["capture_configuration"])
        self.assertIn("separate GHOSTCAP capture service", plan["signed_evidence"])
        self.assertNotIn("writer-" + ("w" * 48), str(plan))
        self.assertTrue(_build_contract()["require_trace_signature"])

    def test_ollama_plan_requires_no_openai_api_key_and_uses_loopback(self):
        plan = build_plan("qwen3:4b-instruct", 5, provider="ollama")
        self.assertEqual(plan["provider"], "ollama")
        self.assertEqual(plan["model_endpoint"], "http://127.0.0.1:11434/v1")
        self.assertIn("No hosted provider key", plan["provider_credential"])
        self.assertIn("local inference", plan["note"])
        self.assertIn("GHOSTCAP_CAPTURE_URL", plan["capture_configuration"])

    def test_ollama_plan_rejects_remote_or_non_local_endpoint(self):
        for endpoint in (
            "https://ollama.example.com/v1",
            "http://192.168.1.20:11434/v1",
            "http://127.0.0.1:11434/v1?token=not-allowed",
            "http://user:pass@127.0.0.1:11434/v1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(ValueError, "local HTTP endpoint"):
                    build_plan("qwen3:4b-instruct", 5, provider="ollama", base_url=endpoint)

    def test_ollama_plan_rejects_latest_alias(self):
        with self.assertRaisesRegex(ValueError, "moving 'latest' alias"):
            build_plan("qwen3:latest", 5, provider="ollama")

    def test_openai_plan_rejects_custom_base_url(self):
        with self.assertRaisesRegex(ValueError, "only supported with"):
            build_plan("gpt-6-luna", 5, provider="openai", base_url="http://127.0.0.1:11434/v1")

    def test_capture_configuration_requires_all_environment_values(self):
        with self.assertRaisesRegex(ValueError, "GHOSTCAP_CAPTURE_URL"):
            load_capture_configuration({})

    def test_capture_configuration_requires_distinct_writer_and_consumer_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            self._write_public_key(key_file)
            environment = self._environment(key_file)
            environment["GHOSTCAP_CAPTURE_CONSUMER_TOKEN"] = environment["GHOSTCAP_CAPTURE_BEARER_TOKEN"]
            with self.assertRaisesRegex(ValueError, "must be different"):
                load_capture_configuration(environment)

    def test_capture_configuration_rejects_remote_plain_http_before_live_run(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            self._write_public_key(key_file)
            environment = self._environment(key_file)
            environment["GHOSTCAP_CAPTURE_URL"] = "http://capture.example.test"
            with self.assertRaisesRegex(ValueError, "must use HTTPS"):
                load_capture_configuration(environment)

    def test_capture_configuration_rejects_non_finite_or_non_positive_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            self._write_public_key(key_file)
            for value in ("nan", "inf", "0", "-1"):
                with self.subTest(value=value):
                    environment = self._environment(key_file)
                    environment["GHOSTCAP_CAPTURE_TIMEOUT"] = value
                    with self.assertRaisesRegex(ValueError, "finite positive"):
                        load_capture_configuration(environment)

    def test_capture_configuration_accepts_distinct_roles_and_pinned_ed25519_public_key(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            public_pem = self._write_public_key(key_file)
            config = load_capture_configuration(self._environment(key_file))
            self.assertEqual(config["public_key_pem"], public_pem)
            self.assertEqual(config["key_id"], "smoke-test-key")
            self.assertNotEqual(config["bearer_token"], config["consumer_token"])
            self.assertEqual(config["timeout"], 10.0)

    def test_capture_configuration_rejects_malformed_public_key_before_live_run(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            key_file.write_text("not a PEM key", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not a valid PEM public key"):
                load_capture_configuration(self._environment(key_file))

    def test_capture_configuration_rejects_invalid_key_id_before_live_run(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "public.pem"
            self._write_public_key(key_file)
            environment = self._environment(key_file)
            environment["GHOSTCAP_CAPTURE_KEY_ID"] = "invalid key id"
            with self.assertRaisesRegex(ValueError, "invalid format"):
                load_capture_configuration(environment)


if __name__ == "__main__":
    unittest.main()
