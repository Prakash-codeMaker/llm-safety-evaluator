"""Prepare, but never sign or upload, a Telegraph evaluation-pool submission.

The exact JSONL bytes are hashed because the EIP-191 upload signature covers that
body hash. This tool deliberately has no private-key or network-write capability.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
from pathlib import Path
from urllib.parse import urlencode

try:
    from .validate_mission10_evalpool import DEFAULT_DATASET, INTENT_ID, load_rows, validate_rows
except ImportError:  # Support direct execution as `python tools/prepare_...py`.
    from validate_mission10_evalpool import DEFAULT_DATASET, INTENT_ID, load_rows, validate_rows

NODE = "https://devnode.telegraphprotocol.com"
CHAIN_ID = 11155111
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def build_signing_request(
    body: bytes,
    submitter: str,
    nonce: str,
    intent_id: str = INTENT_ID,
    chain_id: int = CHAIN_ID,
    node: str = NODE,
) -> dict:
    if not ADDRESS_RE.fullmatch(submitter):
        raise ValueError("submitter must be a 20-byte 0x-prefixed Ethereum address")
    if not 8 <= len(nonce) <= 128:
        raise ValueError("nonce must contain 8 to 128 characters")
    if not body or not body.endswith(b"\n"):
        raise ValueError("JSONL body must be non-empty and end with one newline")
    if b"\x00" in body:
        raise ValueError("JSONL body must not contain NUL bytes")
    body_sha256 = hashlib.sha256(body).hexdigest()
    message = "\n".join((
        "Telegraph eval-pool submission v1",
        f"intent_id: {intent_id}",
        f"body_sha256: {body_sha256}",
        f"nonce: {nonce}",
        f"chain_id: {chain_id}",
    ))
    endpoint = (
        f"{node.rstrip('/')}/api/evalpool/submissions?"
        + urlencode({"intent_id": intent_id, "submitter": submitter})
    )
    return {
        "intent_id": intent_id,
        "submitter": submitter,
        "chain_id": chain_id,
        "endpoint": endpoint,
        "content_type": "application/x-ndjson",
        "body_sha256": body_sha256,
        "nonce": nonce,
        "message_to_sign_with_personal_sign": message,
        "payload_bytes": len(body),
        "upload_performed": False,
        "private_key_used": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--submitter", required=True, help="your Ethereum address; never a private key")
    parser.add_argument("--nonce", help="optional preselected nonce; normally generated automatically")
    parser.add_argument("--output", type=Path, help="optional path for the unsigned request JSON")
    args = parser.parse_args()

    rows = load_rows(args.file)
    errors = validate_rows(rows)
    if errors:
        raise SystemExit(json.dumps({"valid": False, "errors": errors}, indent=2))
    body = args.file.read_bytes()
    nonce = args.nonce or secrets.token_hex(16)
    request = build_signing_request(body, args.submitter, nonce)
    request["rows"] = len(rows)
    request["provenance"] = "synthetic; unverified until independently reviewed"
    rendered = json.dumps(request, indent=2)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
