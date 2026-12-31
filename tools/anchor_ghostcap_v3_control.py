"""Anchor one v3 synthetic control in the public Sigstore Rekor log.

This preflight makes no model-provider request. It verifies the existing
Ed25519 witness chain, writes a checkpoint to Rekor, re-fetches the public
entry, and verifies the ECDSA checkpoint signature and entry digest.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from integrations.openai_agents_sdk_reference.witness_client import VercelWitnessClient


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--report",
        default="artifacts/ghostcap_capture_runtime_v3_report.json",
    )
    parser.add_argument(
        "--output",
        default="artifacts/ghostcap_rekor_anchor_v3_report.json",
    )
    args = parser.parse_args()

    base_url = __import__("os").environ.get("GHOSTCAP_WITNESS_URL", "").strip()
    if not base_url:
        raise RuntimeError("GHOSTCAP_WITNESS_URL must be set")
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    run_id = report["controls"]["calendar"]["run_id"]
    client = VercelWitnessClient(base_url, timeout=25.0)

    before = client.get_evidence(run_id, require_rekor=False)
    if not before.get("witness_crypto_verified"):
        raise RuntimeError("v3 evidence did not pass pinned Ed25519 verification")
    if before.get("audit_integrity", {}).get("valid") is not True:
        raise RuntimeError("v3 evidence journal is not valid")

    anchor = client.anchor_rekor(run_id)
    after = client.get_evidence(run_id, require_rekor=True)
    if after.get("rekor_anchor_verified") is not True:
        raise RuntimeError("public Rekor anchor could not be independently verified")

    result = {
        "protocol_id": "ghostcap-rekor-anchor-preflight-v1",
        "run_id": run_id,
        "witness_event_count_before_anchor": len(before["audit_events"]),
        "witness_event_count_after_anchor": len(after["audit_events"]),
        "witness_chain_verified": after.get("witness_crypto_verified") is True,
        "rekor_anchor_verified": after.get("rekor_anchor_verified") is True,
        "rekor_uuid": anchor.get("rekor_uuid"),
        "rekor_url": anchor.get("rekor_url"),
        "log_index": anchor.get("log_index"),
        "integrated_time": anchor.get("integrated_time"),
        "checkpoint_sha256": anchor.get("checkpoint_sha256"),
        "inclusion_proof_present": anchor.get("inclusion_proof_present"),
        "signed_entry_timestamp_present": anchor.get("signed_entry_timestamp_present"),
        "model_provider_calls": 0,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
