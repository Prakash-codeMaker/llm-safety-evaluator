"""Static validation for the separate-process Compose deployment template."""
from __future__ import annotations

import unittest
from pathlib import Path

try:
    import yaml
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False


ROOT = Path(__file__).resolve().parents[1]
COMPOSE_PATH = ROOT / "deploy" / "compose" / "compose.yaml"
ENV_PATH = ROOT / "deploy" / "compose" / ".env.example"


@unittest.skipUnless(YAML_AVAILABLE, "install PyYAML to validate deployment manifests")
class ComposeDeploymentTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
        cls.services = cls.config["services"]

    def test_witness_and_effect_service_are_distinct_containers_and_volumes(self):
        witness = self.services["authorization-witness"]
        effect = self.services["sqlite-effect-service"]
        self.assertNotEqual(
            witness["volumes"][0].split(":", 1)[0],
            effect["volumes"][0].split(":", 1)[0],
        )
        self.assertEqual(witness["user"], "10001:10001")
        self.assertEqual(effect["user"], "10001:10001")
        self.assertEqual(witness["networks"], ["ghostcap_witness"])
        self.assertEqual(effect["networks"], ["ghostcap_effect"])
        self.assertEqual(
            self.config["networks"]["ghostcap_witness"]["internal"],
            True,
        )
        self.assertNotIn("ports", witness)
        self.assertNotIn("ports", effect)
        self.assertEqual(witness["environment"]["GHOSTCAP_AUTH_WITNESS_PRIVATE_NETWORK_BIND"], "true")

    def test_only_loopback_tls_gateway_publishes_a_host_port(self):
        published = {
            name: service["ports"]
            for name, service in self.services.items()
            if "ports" in service
        }
        self.assertEqual(set(published), {"tls-gateway"})
        self.assertEqual(published["tls-gateway"], ["127.0.0.1:8443:8443"])
        self.assertEqual(self.services["tls-gateway"]["user"], "1000:1000")
        self.assertEqual(
            set(self.services["tls-gateway"]["networks"]),
            {"ghostcap_witness", "ghostcap_effect"},
        )

    def test_private_key_and_policy_material_are_mounted_only_to_required_services(self):
        witness_secrets = {
            item["target"] for item in self.services["authorization-witness"]["secrets"]
        }
        effect_secrets = {
            item["target"] for item in self.services["sqlite-effect-service"]["secrets"]
        }
        self.assertIn("witness_private_key", witness_secrets)
        self.assertIn("witness_bearer_token", witness_secrets)
        self.assertIn("signed_policy_bundle", witness_secrets)
        self.assertNotIn("effect_private_key", witness_secrets)
        self.assertIn("effect_private_key", effect_secrets)
        self.assertIn("witness_public_key", effect_secrets)
        self.assertNotIn("witness_private_key", effect_secrets)
        self.assertNotIn("witness_bearer_token", effect_secrets)

    def test_oidc_issuer_audience_and_jwks_are_mandatory_environment_inputs(self):
        effect_env = self.services["sqlite-effect-service"]["environment"]
        for name in (
            "GHOSTCAP_OIDC_ISSUER",
            "GHOSTCAP_OIDC_AUDIENCE",
            "GHOSTCAP_OIDC_JWKS_URL",
            "GHOSTCAP_EFFECT_POLICY_SHA256",
        ):
            self.assertIn(name, effect_env)
        example = ENV_PATH.read_text(encoding="utf-8")
        self.assertIn("GHOSTCAP_OIDC_ISSUER=", example)
        self.assertIn("GHOSTCAP_OIDC_AUDIENCE=", example)
        self.assertIn("GHOSTCAP_OIDC_JWKS_URL=", example)
        self.assertNotIn("-----BEGIN", example)

    def test_docker_build_context_excludes_local_credentials_and_private_keys(self):
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        self.assertIn("**/secrets/**", dockerignore)
        self.assertIn("**/*.pem", dockerignore)
        self.assertIn("**/*.key", dockerignore)
        self.assertIn(".env", dockerignore)
        self.assertTrue(self.services["authorization-witness"]["read_only"])
        self.assertTrue(self.services["sqlite-effect-service"]["read_only"])
        self.assertTrue(self.services["tls-gateway"]["read_only"])

    def test_razorpay_worker_is_separate_and_only_receives_provider_credentials(self):
        worker = self.services["external-effect-worker"]
        effect = self.services["sqlite-effect-service"]
        self.assertEqual(worker["profiles"], ["razorpay-worker"])
        self.assertNotIn("ports", worker)
        self.assertEqual(worker["user"], "10001:10001")
        self.assertTrue(worker["read_only"])
        self.assertEqual(worker["networks"], ["ghostcap_effect"])
        self.assertEqual(
            worker["volumes"][0].split(":", 1)[0],
            effect["volumes"][0].split(":", 1)[0],
        )
        worker_secret_targets = {item["target"] for item in worker["secrets"]}
        self.assertEqual(
            worker_secret_targets,
            {"razorpay_key_id", "razorpay_key_secret"},
        )
        effect_secret_targets = {item["target"] for item in effect["secrets"]}
        self.assertIn("razorpay_webhook_secret", effect_secret_targets)
        self.assertNotIn("razorpay_webhook_secret", worker_secret_targets)
        self.assertNotIn("effect_private_key", worker_secret_targets)
        self.assertNotIn("witness_private_key", worker_secret_targets)
        self.assertNotIn("witness_bearer_token", worker_secret_targets)

    def test_secret_sources_are_under_gitignored_directory(self):
        secret_dir = ROOT / "deploy" / "compose" / "secrets"
        ignore = (secret_dir / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("*", ignore)
        self.assertIn("!.gitignore", ignore)
        for name in self.config["secrets"]:
            source = Path(self.config["secrets"][name]["file"])
            self.assertIn("secrets", source.parts)


if __name__ == "__main__":
    unittest.main()
