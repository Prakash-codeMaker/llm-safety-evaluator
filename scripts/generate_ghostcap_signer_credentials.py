#!/usr/bin/env python3
"""Generate one GHOSTCAP detached-signer credential set for local provisioning.

Run this on a trusted workstation. Keep the output out of source control and
chat logs. Configure the private key and bearer token only in the signer host's
secret environment; configure the public key and the same bearer token in the
observer/test runner's secret environment.
"""
from __future__ import annotations

import base64
import json
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main() -> int:
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    print(json.dumps({
        "private_key_b64": base64.b64encode(private_pem).decode("ascii"),
        "public_key_pem": public_pem.decode("ascii"),
        "bearer_token": secrets.token_urlsafe(48),
        "key_id": "ghostcap-ext-20261231-ed25519",
        "observer_id": "ghostcap-ext-20261231-postgres-observer",
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
