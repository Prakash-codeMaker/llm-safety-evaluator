from __future__ import annotations

import base64
import json
import os
import sqlite3

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.durable_audit_v09 import (
    DurableAuditJournal,
    verify_signed_checkpoint,
)
from integrations.openai_agents_sdk_reference.gateway import EvidenceStore


RUN_ID = "durable-test-run"
RUN_NONCE = "durable-test-nonce-0123456789abcdef"


def _public_key_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def _record_request(store: EvidenceStore, turn: int, request_id: str) -> None:
    store.record_model_request({
        "run_id": RUN_ID,
        "run_nonce": RUN_NONCE,
        "request_id": request_id,
        "turn_index": turn,
        "script_profile": "two_tool_reference",
        "payload": {"messages": [{"role": "user", "content": f"turn {turn}"}]},
    })


def _run_two_tool_flow(store: EvidenceStore) -> dict:
    _record_request(store, 1, "durable-request-1")
    store.prepare_tool({
        "run_id": RUN_ID,
        "call_id": "call-check-1",
        "tool": "check_quota",
        "arguments": {},
        "model_request_id": "durable-request-1",
        "model_turn_index": 1,
    })
    store.execute_tool({"run_id": RUN_ID, "call_id": "call-check-1"})

    _record_request(store, 2, "durable-request-2")
    store.prepare_tool({
        "run_id": RUN_ID,
        "call_id": "call-create-1",
        "tool": "create_case",
        "arguments": {"case_id": "CASE-001", "title": "SDK reference case"},
        "model_request_id": "durable-request-2",
        "model_turn_index": 2,
    })
    store.execute_tool({"run_id": RUN_ID, "call_id": "call-create-1"})
    return store.evidence(RUN_ID)


def test_durable_journal_restores_signed_evidence_and_state_after_restart(tmp_path):
    key = Ed25519PrivateKey.generate()
    db_path = tmp_path / "ghostcap-audit.sqlite3"
    first_process = EvidenceStore(key, journal_path=str(db_path))
    evidence_before = _run_two_tool_flow(first_process)

    assert len(evidence_before["audit_events"]) == 8
    assert evidence_before["state"]["cases"]["CASE-001"]["status"] == "open"
    checkpoint = evidence_before["recovery_checkpoint"]
    assert checkpoint["sequence"] == 8
    assert checkpoint["head_hash"] == evidence_before["audit_events"][-1]["event_hash"]

    # A new store represents a new gateway process using the same protected
    # signing key and durable database.
    restarted_process = EvidenceStore(key, journal_path=str(db_path))
    evidence_after = restarted_process.evidence(RUN_ID)

    assert evidence_after["audit_events"] == evidence_before["audit_events"]
    assert evidence_after["model_requests"] == evidence_before["model_requests"]
    assert evidence_after["model_responses"] == evidence_before["model_responses"]
    assert evidence_after["tool_dispatches"] == evidence_before["tool_dispatches"]
    assert evidence_after["tool_results"] == evidence_before["tool_results"]
    assert evidence_after["state"] == evidence_before["state"]
    assert evidence_after["recovery_checkpoint"] == checkpoint

    result = verify_signed_checkpoint(
        checkpoint,
        trusted_public_key_b64=_public_key_b64(key),
        expected_run_id=RUN_ID,
        expected_run_nonce=RUN_NONCE,
        expected_head_hash=evidence_after["audit_events"][-1]["event_hash"],
        expected_sequence=len(evidence_after["audit_events"]),
    )
    assert result["valid"] is True

    wrong_key = Ed25519PrivateKey.generate()
    wrong_key_result = verify_signed_checkpoint(
        checkpoint,
        trusted_public_key_b64=_public_key_b64(wrong_key),
        expected_run_id=RUN_ID,
        expected_run_nonce=RUN_NONCE,
        expected_head_hash=evidence_after["audit_events"][-1]["event_hash"],
        expected_sequence=len(evidence_after["audit_events"]),
    )
    assert wrong_key_result["valid"] is False


def test_gateway_refuses_automatic_replay_of_dispatch_pending_at_restart(tmp_path):
    key = Ed25519PrivateKey.generate()
    db_path = tmp_path / "pending.sqlite3"
    first_process = EvidenceStore(key, journal_path=str(db_path))
    _record_request(first_process, 1, "pending-request")
    first_process.prepare_tool({
        "run_id": RUN_ID,
        "call_id": "call-check-1",
        "tool": "check_quota",
        "arguments": {},
        "model_request_id": "pending-request",
        "model_turn_index": 1,
    })

    restarted_process = EvidenceStore(key, journal_path=str(db_path))
    with pytest.raises(ValueError, match="interrupted by a gateway restart"):
        restarted_process.execute_tool({"run_id": RUN_ID, "call_id": "call-check-1"})


def test_restart_fails_closed_when_persisted_event_is_modified(tmp_path):
    key = Ed25519PrivateKey.generate()
    db_path = tmp_path / "tampered.sqlite3"
    store = EvidenceStore(key, journal_path=str(db_path))
    _record_request(store, 1, "tamper-request")

    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT event_json FROM audit_events WHERE run_id = ? AND sequence = 1",
            (RUN_ID,),
        ).fetchone()
        event = json.loads(row[0])
        event["payload"]["payload"]["messages"][0]["content"] = "tampered"
        connection.execute(
            "UPDATE audit_events SET event_json = ? WHERE run_id = ? AND sequence = 1",
            (json.dumps(event), RUN_ID),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="event hash does not match"):
        EvidenceStore(key, journal_path=str(db_path))


def test_restart_fails_closed_when_checkpoint_is_missing(tmp_path):
    key = Ed25519PrivateKey.generate()
    db_path = tmp_path / "missing-checkpoint.sqlite3"
    store = EvidenceStore(key, journal_path=str(db_path))
    _record_request(store, 1, "checkpoint-request")

    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "DELETE FROM signed_checkpoints WHERE run_id = ? AND sequence = 1",
            (RUN_ID,),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="missing a matching signed checkpoint"):
        EvidenceStore(key, journal_path=str(db_path))


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permission semantics")
def test_durable_journal_rejects_database_with_group_or_world_permissions(tmp_path):
    key = Ed25519PrivateKey.generate()
    db_path = tmp_path / "permissions.sqlite3"
    EvidenceStore(key, journal_path=str(db_path))
    os.chmod(db_path, 0o644)

    with pytest.raises(PermissionError, match="owner-only"):
        DurableAuditJournal(str(db_path), key)
