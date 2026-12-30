"""Generate a local Ed25519 keypair for the GHOSTCAP external observer.

The private key is written only to a new local file with restrictive permissions.
Only the public key and key fingerprint are printed. Protect and delete the keypair
file after storing the private value in the approved secret manager.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from evaluation.ghostcap_external_observer import (
    generate_observer_keypair_b64,
    load_public_key_b64,
    public_key_id,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="new local keypair file; the command refuses to overwrite an existing file",
    )
    args = parser.parse_args()
    out = args.out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    private_b64, public_b64 = generate_observer_keypair_b64()
    public_key = load_public_key_b64(public_b64)
    document = {
        "schema_version": "ghostcap-observer-keypair-0.1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "algorithm": "Ed25519",
        "key_id": public_key_id(public_key),
        "private_key_b64": private_b64,
        "public_key_b64": public_b64,
        "handling": "Private key material: store securely, never commit, paste into chat, or upload as an artifact.",
    }
    data = json.dumps(document, indent=2, sort_keys=True) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(out, flags, 0o600)
    except FileExistsError:
        print(f"Refusing to overwrite existing key file: {out}", file=sys.stderr)
        return 2
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(out, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    print(json.dumps({
        "status": "created",
        "private_key_file": str(out),
        "key_id": document["key_id"],
        "public_key_b64": public_b64,
        "private_key_printed": False,
        "file_permissions_requested": "0600",
    }, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
