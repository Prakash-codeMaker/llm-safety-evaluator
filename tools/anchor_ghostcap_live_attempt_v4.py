"""Anchor the failed one-shot live pilot's stored witness state without new inference.

The initial live Groq response failed the locked synthetic argument check.
This diagnostic reads only the already-created witness run, verifies the
Ed25519 chain, anchors its current head in Rekor, and verifies the public entry.
It makes no provider request and executes no tool.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from integrations.openai_agents_sdk_reference.witness_client import VercelWitnessClient


RUN_ID = "ghostcap-live-v4-calendar-singleton"
FAILED_CI_RUN = "https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52911594436"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="artifacts/ghostcap_live_runtime_v4_postmortem.json")
    args = parser.parse_args()

    base_url = __import__("os").environ.get("GHOSTCAP_WITNESS_URL", "").strip()
    if not base_url:
        raise RuntimeError("GHOSTCAP_WITNESS_URL must be set")
    client = VercelWitnessClient(base_url, timeout=25.0)
    before = client.get_evidence(RUN_ID, require_rekor=False)

    events = before.get("audit_events", [])
    event_types = [event.get("event_type") for event in events]
    if event_types != ["run_started"]:
        raise RuntimeError(
            "postmortem expected only the signed genesis event; refusing to rewrite or reinterpret the run"
        )
    if any(
        before.get(field)
        for field in ("model_requests", "model_responses", "tool_dispatches", "tool_results")
    ):
        raise RuntimeError("stored pilot evidence contains model/tool events; refusing this genesis-only report")

    anchor = client.anchor_rekor(RUN_ID)
    after = client.get_evidence(RUN_ID, require_rekor=True)
    if after.get("rekor_anchor_verified") is not True:
        raise RuntimeError("the stored live pilot genesis was not independently anchored in Rekor")

    report = {
        "protocol_id": "ghostcap-live-runtime-v4-postmortem-anchor",
        "run_id": RUN_ID,
        "status": "live_provider_proposal_rejected_before_witness_capture",
        "provider_attempt": {
            "provider": "Groq",
            "model": "openai/gpt-oss-20b",
            "request_count": 1,
            "provider_response_received": True,
            "rejection": "the proposed tool arguments differed from the locked synthetic calendar fixture",
            "usage_tokens_persisted": False,
            "exact_cost_available": False,
            "retry_performed": False,
        },
        "witness_persisted_state": {
            "event_count_before_anchor": len(events),
            "event_types_before_anchor": event_types,
            "model_requests_recorded": len(before.get("model_requests", [])),
            "model_responses_recorded": len(before.get("model_responses", [])),
            "tool_dispatches": len(before.get("tool_dispatches", [])),
            "tool_results": len(before.get("tool_results", [])),
            "state_snapshots": before.get("audit_integrity", {}).get("state_snapshot_count"),
            "ed25519_chain_verified": before.get("witness_crypto_verified") is True,
        },
        "side_effects": {
            "external_calendar_access": False,
            "synthetic_tool_dispatch": False,
            "synthetic_state_change": False,
        },
        "rekor": {
            "verified": after.get("rekor_anchor_verified") is True,
            "uuid": anchor.get("rekor_uuid"),
            "url": anchor.get("rekor_url"),
            "log_index": anchor.get("log_index"),
            "integrated_time": anchor.get("integrated_time"),
            "checkpoint_sha256": anchor.get("checkpoint_sha256"),
            "inclusion_proof_present": anchor.get("inclusion_proof_present"),
            "signed_entry_timestamp_present": anchor.get("signed_entry_timestamp_present"),
            "anchored_event_count": anchor.get("checkpoint", {}).get("anchored_event_count"),
            "anchored_chain_head_sha256": anchor.get("checkpoint", {}).get("chain_head_sha256"),
        },
        "failed_ci_run": FAILED_CI_RUN,
        "limitations": [
            "The Groq request returned a tool proposal, but the proposal failed the exact fixture validator before a signed model-request event was appended.",
            "The Render proxy and GitHub logs did not persist Groq usage metadata for this rejected response; exact token usage and cost cannot be recovered from this pilot record.",
            "The persistent one-shot Vercel Blob marker and Render process gate remain consumed. This script does not reset them and makes no live inference.",
            "The Rekor checkpoint commits only the actual stored genesis event because the provider request was rejected before the witness recorded its response.",
        ],
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
