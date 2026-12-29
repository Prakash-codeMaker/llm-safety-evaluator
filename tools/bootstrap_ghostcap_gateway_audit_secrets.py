#!/usr/bin/env python3
"""Create first-run GHOSTCAP gateway Ed25519 and bearer-token files.

The private key and client token are written with exclusive creation and
owner-only permissions. The script prints only the public key and key ID.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _write_new(path: Path, content: bytes, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb", closefd=True) as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()

    directory = args.directory.expanduser()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("secrets directory must be a regular directory")
    if os.name != "nt":
        os.chmod(directory, 0o700)

    key_path = directory / "gateway-ed25519.pem"
    token_path = directory / "client-token"
    public_path = directory / "gateway-public-key.b64"
    signing_key = Ed25519PrivateKey.generate()
    public_bytes = signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    private_pem = signing_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_b64 = base64.b64encode(public_bytes).decode("ascii")
    token = os.urandom(48).hex()

    _write_new(key_path, private_pem, 0o600)
    _write_new(token_path, (token + "\n").encode("ascii"), 0o600)
    _write_new(public_path, (public_b64 + "\n").encode("ascii"), 0o644)

    print("GHOSTCAP gateway secrets created.")
    print(f"Private key: {key_path} (0600; do not copy to the agent runtime)")
    print(f"Client token: {token_path} (0600; provision to approved clients only)")
    print(f"Pinned public key: {public_path}")
    print(f"Gateway key ID: {hashlib.sha256(public_bytes).hexdigest()}")
    print(f"Public key base64: {public_b64}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
