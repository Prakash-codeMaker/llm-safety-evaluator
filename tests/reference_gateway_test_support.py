"""Shared isolated gateway bootstrap for authenticated integration tests."""
from __future__ import annotations

import base64
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

class GatewayProcessMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from integrations.openai_agents_sdk_reference.reference import EvidenceGatewayClient

        cls._gateway_tempdir = tempfile.TemporaryDirectory(prefix="ghostcap-gateway-test-")
        temp_root = Path(cls._gateway_tempdir.name)

        private_key = Ed25519PrivateKey.generate()
        private_key_path = temp_root / "observer-ed25519-private.pem"
        private_key_path.write_bytes(
            private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        if os.name != "nt":
            private_key_path.chmod(0o600)

        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        cls.observer_public_key_b64 = base64.b64encode(public_key).decode("ascii")
        cls.gateway_token = secrets.token_urlsafe(48)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        sock.close()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        env = os.environ.copy()
        env["GHOSTCAP_GATEWAY_TOKEN"] = cls.gateway_token
        root = Path(__file__).resolve().parents[1]
        cls.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "integrations.openai_agents_sdk_reference.gateway",
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.port),
                "--signing-key-file",
                str(private_key_path),
            ],
            cwd=root,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        cls.client = EvidenceGatewayClient(cls.base_url, auth_token=cls.gateway_token)
        deadline = time.time() + 10
        while time.time() < deadline:
            if cls.process.poll() is not None:
                stderr = cls.process.stderr.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"reference gateway exited early: {stderr}")
            try:
                cls.client.health()
                break
            except Exception:
                time.sleep(0.1)
        else:
            cls.process.terminate()
            raise RuntimeError("reference gateway did not become healthy")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "process", None) is not None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)
            if cls.process.stderr:
                cls.process.stderr.close()
        if getattr(cls, "_gateway_tempdir", None) is not None:
            cls._gateway_tempdir.cleanup()
        super().tearDownClass()
