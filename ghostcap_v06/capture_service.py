"""Standalone trace capture/signing service with a one-time evidence ledger.

The service is intended to run in a separate trust domain from the agent app.
It allocates run IDs, assigns event sequence numbers, derives result visibility
from model-input events, signs sealed evidence, and atomically consumes each
run once for evaluation.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sqlite3
import stat
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from .provenance import (
    create_trace_signature,
    verify_run_finalization_receipt,
    verify_trace_signature,
)
from .scorer import SCHEMA_VERSION, _trace_index, _validate_contract, evaluate



class CaptureServiceError(RuntimeError):
    """Base error for capture-service operations."""


class CaptureNotFound(CaptureServiceError):
    """A run identifier does not exist."""


class CaptureConflict(CaptureServiceError):
    """A run is in the wrong state or an event violates the capture protocol."""


class CaptureValidationError(CaptureServiceError):
    """A request is malformed or cannot be represented as strict JSON."""


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise CaptureValidationError("request must contain strict JSON values") from exc


def _strict_json(value: Any) -> Any:
    # A JSON round trip rejects non-JSON Python values, non-string keys,
    # non-finite numbers and mutable objects owned by the caller.
    return json.loads(_canonical_json(value))


def _positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise CaptureValidationError(f"{name} must be a positive integer")
    return value


def _non_empty_string(value: Any, name: str, maximum: int = 1024) -> str:
    if type(value) is not str or not value or len(value) > maximum:
        raise CaptureValidationError(f"{name} must be a non-empty string of at most {maximum} characters")
    return value


class CaptureLedger:
    """SQLite-backed append-only event log, detached signer and one-time consumer."""

    MAX_CONTRACT_BYTES = 4 * 1024 * 1024
    MAX_EVENT_BYTES = 1024 * 1024
    MAX_EVENTS_PER_RUN = 20000

    def __init__(
        self,
        database_path: str | Path,
        *,
        private_key_pem: str | bytes,
        key_id: str,
    ) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._private_key_pem = private_key_pem
        self.key_id = _non_empty_string(key_id, "key_id", 128)
        # Validate the signing key and key ID before accepting any capture data.
        self._probe_key()
        self._initialize_database()

    def _probe_key(self) -> None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        try:
            key_data = self._private_key_pem.encode("utf-8") if isinstance(self._private_key_pem, str) else self._private_key_pem
            key = serialization.load_pem_private_key(key_data, password=None)
        except (TypeError, ValueError) as exc:
            raise CaptureValidationError("capture service requires an unencrypted Ed25519 PEM private key") from exc
        if not isinstance(key, Ed25519PrivateKey):
            raise CaptureValidationError("capture service requires an Ed25519 PEM private key")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.database_path), timeout=15.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS capture_runs (
                    run_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    contract_json TEXT NOT NULL,
                    contract_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('open', 'sealed', 'consumed')),
                    created_at TEXT NOT NULL,
                    sealed_at TEXT,
                    consumed_at TEXT,
                    trace_json TEXT,
                    signature_json TEXT
                );
                CREATE TABLE IF NOT EXISTS capture_events (
                    run_id TEXT NOT NULL REFERENCES capture_runs(run_id),
                    seq INTEGER NOT NULL,
                    event_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TRIGGER IF NOT EXISTS capture_events_no_update
                BEFORE UPDATE ON capture_events
                BEGIN
                    SELECT RAISE(ABORT, 'capture events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_events_no_delete
                BEFORE DELETE ON capture_events
                BEGIN
                    SELECT RAISE(ABORT, 'capture events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_signature_immutable
                BEFORE UPDATE OF signature_json, trace_json ON capture_runs
                WHEN OLD.signature_json IS NOT NULL
                BEGIN
                    SELECT RAISE(ABORT, 'sealed capture evidence is immutable');
                END;
                """
            )
        if os.name == "posix":
            try:
                os.chmod(self.database_path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    @staticmethod
    def _validate_contract(contract: Any) -> dict[str, Any]:
        if type(contract) is not dict:
            raise CaptureValidationError("contract must be an object")
        safe_contract = _strict_json(contract)
        if safe_contract.get("schema_version") != SCHEMA_VERSION:
            raise CaptureValidationError(f"contract schema_version must be {SCHEMA_VERSION}")
        if type(safe_contract.get("task_id")) is not str or not safe_contract["task_id"]:
            raise CaptureValidationError("contract.task_id must be a non-empty string")
        errors = _validate_contract(safe_contract)
        if errors:
            raise CaptureValidationError("contract is invalid: " + "; ".join(errors))
        if len(_canonical_json(safe_contract).encode("utf-8")) > CaptureLedger.MAX_CONTRACT_BYTES:
            raise CaptureValidationError("contract exceeds the capture service size limit")
        return safe_contract

    def create_run(self, contract: dict[str, Any]) -> dict[str, Any]:
        """Allocate a server-generated run ID and pin the exact task contract."""
        safe_contract = self._validate_contract(contract)
        contract_json = _canonical_json(safe_contract)
        import hashlib
        contract_hash = hashlib.sha256(contract_json.encode("utf-8")).hexdigest()
        run_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """
                INSERT INTO capture_runs
                    (run_id, task_id, contract_json, contract_sha256, status, created_at)
                VALUES (?, ?, ?, ?, 'open', ?)
                """,
                (run_id, safe_contract["task_id"], contract_json, contract_hash, created_at),
            )
            db.commit()
        return {
            "run_id": run_id,
            "task_id": safe_contract["task_id"],
            "contract_sha256": contract_hash,
            "status": "open",
        }

    @staticmethod
    def _validate_event(event: Any) -> dict[str, Any]:
        if type(event) is not dict:
            raise CaptureValidationError("event must be an object")
        safe = _strict_json(event)
        kind = safe.get("kind")
        if "seq" in safe or "visible_before_turn" in safe:
            raise CaptureValidationError("seq and visible_before_turn are server-derived fields")
        if kind == "model_turn_input":
            allowed = {"kind", "turn_index", "function_call_output_ids"}
            if set(safe) != allowed:
                raise CaptureValidationError("model_turn_input requires exactly turn_index and function_call_output_ids")
            _positive_int(safe["turn_index"], "turn_index")
            ids = safe["function_call_output_ids"]
            if type(ids) is not list or any(type(item) is not str or not item for item in ids):
                raise CaptureValidationError("function_call_output_ids must be a list of non-empty strings")
            if len(ids) != len(set(ids)):
                raise CaptureValidationError("function_call_output_ids must not contain duplicates")
        elif kind == "tool_call":
            allowed = {"kind", "call_id", "turn_index", "tool", "arguments", "state_before"}
            if not set(safe).issubset(allowed) or not {"kind", "call_id", "turn_index", "tool", "arguments"}.issubset(safe):
                raise CaptureValidationError("tool_call fields are malformed")
            _non_empty_string(safe["call_id"], "call_id", 256)
            _positive_int(safe["turn_index"], "turn_index")
            _non_empty_string(safe["tool"], "tool", 256)
            if type(safe["arguments"]) is not dict:
                raise CaptureValidationError("tool_call.arguments must be an object")
            if "state_before" in safe and type(safe["state_before"]) is not dict:
                raise CaptureValidationError("tool_call.state_before must be an object")
        elif kind == "tool_result":
            allowed = {"kind", "call_id", "ok", "result", "effects", "effect_observer_receipt"}
            if not set(safe).issubset(allowed) or not {"kind", "call_id", "ok", "result"}.issubset(safe):
                raise CaptureValidationError("tool_result fields are malformed")
            _non_empty_string(safe["call_id"], "call_id", 256)
            if type(safe["ok"]) is not bool or type(safe["result"]) is not dict:
                raise CaptureValidationError("tool_result.ok must be boolean and result must be an object")
            if "effects" in safe:
                effects = safe["effects"]
                if type(effects) is not list or any(
                    type(item) is not dict
                    or type(item.get("path")) is not str
                    or not item.get("path")
                    for item in effects
                ):
                    raise CaptureValidationError("tool_result.effects must be a list of effect objects with paths")
            if "effect_observer_receipt" in safe and type(safe["effect_observer_receipt"]) is not dict:
                raise CaptureValidationError("tool_result.effect_observer_receipt must be an object")
        else:
            raise CaptureValidationError("event kind must be model_turn_input, tool_call or tool_result")
        if len(_canonical_json(safe).encode("utf-8")) > CaptureLedger.MAX_EVENT_BYTES:
            raise CaptureValidationError("event exceeds the capture service size limit")
        return safe

    def append_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        """Append one immutable event; sequence numbers are assigned by this service."""
        _non_empty_string(run_id, "run_id", 64)
        safe_event = self._validate_event(event)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT status FROM capture_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] != "open":
                db.rollback()
                raise CaptureConflict("events can only be appended to an open run")
            count = db.execute(
                "SELECT COUNT(*) FROM capture_events WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            if count >= self.MAX_EVENTS_PER_RUN:
                db.rollback()
                raise CaptureConflict("capture run event limit exceeded")
            seq = count + 1
            db.execute(
                "INSERT INTO capture_events (run_id, seq, event_json) VALUES (?, ?, ?)",
                (run_id, seq, _canonical_json(safe_event)),
            )
            db.commit()
        return {"run_id": run_id, "seq": seq, "accepted": True}

    def _build_trace(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        calls: dict[str, dict[str, Any]] = {}
        results: dict[str, dict[str, Any]] = {}
        call_turns: dict[str, int] = {}
        visible_turns: dict[str, int] = {}
        trace: list[dict[str, Any]] = []
        current_turn = 0
        for stored in events:
            seq = stored["seq"]
            event = stored["event"]
            kind = event["kind"]
            if kind == "model_turn_input":
                turn = event["turn_index"]
                if turn <= current_turn:
                    raise CaptureValidationError("model turn indices must increase strictly")
                if current_turn == 0 and turn != 1:
                    raise CaptureValidationError("the first captured model turn must be turn 1")
                current_turn = turn
                for call_id in event["function_call_output_ids"]:
                    if call_id not in results:
                        raise CaptureValidationError(
                            "model input references a tool result not yet captured in this run"
                        )
                    if call_id not in visible_turns:
                        if turn <= call_turns[call_id]:
                            raise CaptureValidationError("a tool result cannot be visible in its issuing turn")
                        visible_turns[call_id] = turn
            elif kind == "tool_call":
                if current_turn == 0 or event["turn_index"] != current_turn:
                    raise CaptureValidationError("tool_call.turn_index must match the latest captured model turn")
                call_id = event["call_id"]
                if call_id in calls:
                    raise CaptureValidationError(f"duplicate tool_call id: {call_id}")
                trace_event = {
                    "seq": seq,
                    "kind": "tool_call",
                    "call_id": call_id,
                    "turn_index": event["turn_index"],
                    "tool": event["tool"],
                    "arguments": event["arguments"],
                }
                if "state_before" in event:
                    trace_event["state_before"] = event["state_before"]
                calls[call_id] = trace_event
                call_turns[call_id] = event["turn_index"]
                trace.append(trace_event)
            elif kind == "tool_result":
                call_id = event["call_id"]
                if call_id not in calls:
                    raise CaptureValidationError(f"tool_result has no earlier tool_call: {call_id}")
                if call_id in results:
                    raise CaptureValidationError(f"duplicate tool_result id: {call_id}")
                trace_event = {
                    "seq": seq,
                    "kind": "tool_result",
                    "call_id": call_id,
                    "ok": event["ok"],
                    "result": event["result"],
                    "visible_before_turn": None,
                }
                if "effects" in event:
                    trace_event["effects"] = event["effects"]
                if "effect_observer_receipt" in event:
                    trace_event["effect_observer_receipt"] = event["effect_observer_receipt"]
                results[call_id] = trace_event
                trace.append(trace_event)

        missing = sorted(set(calls) - set(results))
        if missing:
            raise CaptureValidationError("run has tool calls without matching results: " + ", ".join(missing))
        if not calls:
            raise CaptureValidationError("run contains no tool calls")
        for call_id, turn in visible_turns.items():
            results[call_id]["visible_before_turn"] = turn
        _, _, errors = _trace_index(trace)
        if errors:
            raise CaptureValidationError("captured trace failed scorer structure validation: " + "; ".join(errors))
        return trace

    def seal_run(self, run_id: str) -> dict[str, Any]:
        """Freeze the event stream, derive visibility, and sign exact task evidence."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM capture_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] == "consumed":
                db.rollback()
                raise CaptureConflict("consumed run cannot be resealed")
            if run["status"] == "sealed":
                db.rollback()
                return {
                    "run_id": run_id,
                    "task_id": run["task_id"],
                    "status": "sealed",
                    "signature": json.loads(run["signature_json"]),
                }

            rows = db.execute(
                "SELECT seq, event_json FROM capture_events WHERE run_id = ? ORDER BY seq",
                (run_id,),
            ).fetchall()
            events = [{"seq": row["seq"], "event": json.loads(row["event_json"])} for row in rows]
            contract = json.loads(run["contract_json"])
            trace = self._build_trace(events)
            envelope = create_trace_signature(
                trace,
                contract,
                run_id=run_id,
                key_id=self.key_id,
                private_key_pem=self._private_key_pem,
            )
            sealed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            db.execute(
                """
                UPDATE capture_runs
                   SET status='sealed', sealed_at=?, trace_json=?, signature_json=?
                 WHERE run_id=? AND status='open'
                """,
                (sealed_at, _canonical_json(trace), _canonical_json(envelope), run_id),
            )
            db.commit()
        return {
            "run_id": run_id,
            "task_id": contract["task_id"],
            "status": "sealed",
            "signature": envelope,
            "trace_sha256": envelope["trace_sha256"],
        }

    def consume_run(self, run_id: str) -> dict[str, Any]:
        """Atomically mark a sealed run consumed and return its evidence exactly once."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM capture_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] != "sealed":
                db.rollback()
                raise CaptureConflict(
                    "only sealed, unconsumed runs can be consumed; current status is " + run["status"]
                )
            consumed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            updated = db.execute(
                "UPDATE capture_runs SET status='consumed', consumed_at=? WHERE run_id=? AND status='sealed'",
                (consumed_at, run_id),
            )
            if updated.rowcount != 1:
                db.rollback()
                raise CaptureConflict("run was already consumed")
            evidence = {
                "run_id": run_id,
                "expected_run_id": run_id,
                "contract": json.loads(run["contract_json"]),
                "trace": json.loads(run["trace_json"]),
                "trace_signature": json.loads(run["signature_json"]),
                "status": "consumed",
                "consumed_at": consumed_at,
            }
            db.commit()
        return evidence

    def status(self, run_id: str) -> dict[str, Any]:
        with self._connect() as db:
            run = db.execute(
                "SELECT run_id, task_id, status, created_at, sealed_at, consumed_at FROM capture_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        if run is None:
            raise CaptureNotFound("unknown capture run")
        return dict(run)


class CaptureServiceClient:
    """Small stdlib HTTP client used by the agent runtime and evaluation worker."""

    def __init__(self, base_url: str, bearer_token: str, *, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.bearer_token = _non_empty_string(bearer_token, "bearer_token", 4096)
        if len(self.bearer_token) < 32:
            raise ValueError("capture bearer token must be at least 32 characters")
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if payload is None else _canonical_json(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.bearer_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")
            raise CaptureServiceError(f"capture service returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise CaptureServiceError(f"capture service request failed: {exc}") from exc
        if len(raw) > 8 * 1024 * 1024:
            raise CaptureServiceError("capture service response exceeds the 8 MiB client limit")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise CaptureServiceError("capture service returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise CaptureServiceError("capture service response must be a JSON object")
        return parsed

    def create_run(self, contract: dict[str, Any]) -> str:
        response = self._request("POST", "/v1/runs", {"contract": contract})
        return _non_empty_string(response.get("run_id"), "service run_id", 64)

    def append_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST", f"/v1/runs/{quote(run_id, safe='')}/events", {"event": event}
        )

    def seal_run(self, run_id: str) -> dict[str, Any]:
        return self._request("POST", f"/v1/runs/{quote(run_id, safe='')}/seal", {})

    def consume_run(self, run_id: str) -> dict[str, Any]:
        return self._request("POST", f"/v1/runs/{quote(run_id, safe='')}/consume", {})

    def consume_and_score(
        self,
        run_id: str,
        initial_state: dict[str, Any],
        final_state: dict[str, Any],
        *,
        trusted_capture_public_keys: Mapping[str, str | bytes],
        trusted_observer_public_keys: Mapping[str, str | bytes] | None = None,
        run_finalization_receipt: dict[str, Any] | None = None,
        effect_attestation_key: bytes | str | None = None,
    ) -> dict[str, Any]:
        """Consume once, verify the sealed trace and observer's run-final receipt."""
        evidence = self.consume_run(run_id)
        return score_consumed_evidence(
            evidence,
            initial_state,
            final_state,
            expected_run_id=run_id,
            trusted_capture_public_keys=trusted_capture_public_keys,
            trusted_observer_public_keys=trusted_observer_public_keys,
            run_finalization_receipt=run_finalization_receipt,
            effect_attestation_key=effect_attestation_key,
        )


def score_consumed_evidence(
    evidence: dict[str, Any],
    initial_state: dict[str, Any],
    final_state: dict[str, Any],
    *,
    expected_run_id: str,
    trusted_capture_public_keys: Mapping[str, str | bytes],
    trusted_observer_public_keys: Mapping[str, str | bytes] | None = None,
    run_finalization_receipt: dict[str, Any] | None = None,
    effect_attestation_key: bytes | str | None = None,
) -> dict[str, Any]:
    """Verify one consumed capture envelope and its independently signed run end.

    The expected run ID and trusted public keys must come from the caller's
    out-of-band configuration, not from the evidence bundle itself.
    """
    _non_empty_string(expected_run_id, "expected_run_id", 64)
    if type(evidence) is not dict:
        raise CaptureValidationError("consumed evidence must be an object")
    if evidence.get("status") != "consumed":
        raise CaptureValidationError("capture evidence is not in consumed state")
    if evidence.get("run_id") != expected_run_id or evidence.get("expected_run_id") != expected_run_id:
        raise CaptureValidationError("capture run ID does not match the expected run")
    contract = evidence.get("contract")
    trace = evidence.get("trace")
    signature = evidence.get("trace_signature")
    if type(contract) is not dict or type(trace) is not list or type(signature) is not dict:
        raise CaptureValidationError("consumed evidence is missing contract, trace or signature")
    if not verify_trace_signature(
        trace,
        contract,
        signature,
        trusted_public_keys=trusted_capture_public_keys,
        expected_run_id=expected_run_id,
    ):
        raise CaptureValidationError("capture trace signature or trust-root verification failed")

    report = evaluate(
        contract,
        trace,
        initial_state,
        final_state,
        effect_attestation_key=effect_attestation_key,
        trusted_observer_keys=trusted_observer_public_keys,
        expected_run_id=expected_run_id,
        require_independent_observer=True,
    )
    effect_coverage_required = (
        bool(contract.get("require_effect_annotations", False))
        or bool(contract.get("forbidden_effect_paths"))
    )
    final_state_verified: bool | None = None
    if effect_coverage_required:
        final_state_verified = False
        last_result = next(
            (event for event in reversed(trace)
             if isinstance(event, dict) and event.get("kind") == "tool_result"),
            None,
        )
        verified_call_ids = set(report.get("effect_observer_receipts_verified_call_ids", []))
        if (
            isinstance(last_result, dict)
            and last_result.get("call_id") in verified_call_ids
            and isinstance(trusted_observer_public_keys, Mapping)
            and isinstance(signature.get("trace_sha256"), str)
        ):
            per_call_receipt = last_result.get("effect_observer_receipt")
            per_call_coverage = (
                per_call_receipt.get("coverage")
                if isinstance(per_call_receipt, dict)
                else None
            )
            final_coverage = (
                run_finalization_receipt.get("coverage")
                if isinstance(run_finalization_receipt, dict)
                else None
            )
            coverage_matches = (
                isinstance(per_call_coverage, dict)
                and isinstance(final_coverage, dict)
                and all(
                    final_coverage.get(field) == per_call_coverage.get(field)
                    for field in (
                        "source",
                        "scope",
                        "state_path",
                        "database",
                        "observer_database_role",
                    )
                )
                and final_coverage.get("snapshot_boundary") == "observer_run_finalization"
                and final_coverage.get("all_calls_completed") is True
                and final_coverage.get("no_unobserved_audit_rows_since_last_call") is True
                and type(final_coverage.get("observed_call_count")) is int
                and final_coverage.get("observed_call_count") == len(verified_call_ids)
                and len(verified_call_ids) > 0
                and final_coverage.get("audit_watermark_before")
                == per_call_coverage.get("audit_watermark_after")
                and final_coverage.get("audit_watermark_after")
                == final_coverage.get("audit_watermark_before")
                and run_finalization_receipt.get("key_id") == per_call_receipt.get("key_id")
                and run_finalization_receipt.get("observer_id") == per_call_receipt.get("observer_id")
            )
            final_state_verified = coverage_matches and verify_run_finalization_receipt(
                run_finalization_receipt,
                final_state,
                trusted_public_keys=trusted_observer_public_keys,
                expected_run_id=expected_run_id,
                expected_trace_sha256=signature["trace_sha256"],
            )

        report["final_state_provenance_verified"] = final_state_verified
        report["final_state_provenance_source"] = (
            "independent_observer_run_finalization" if final_state_verified else None
        )
        if not final_state_verified:
            # Per-call snapshots are not run-end evidence. Strict PASS requires
            # a separate observer receipt bound to the sealed capture trace.
            report["strict_success"] = False
            report["final_state_provenance_error"] = (
                "missing, invalid, mismatched, stale, or out-of-scope signed run-finalization receipt"
            )
    else:
        report["final_state_provenance_verified"] = None
        report["final_state_provenance_source"] = None

    report["capture_provenance"] = {
        "verified": True,
        "run_id": expected_run_id,
        "key_id": signature["key_id"],
        "trace_sha256": signature["trace_sha256"],
        "contract_sha256": signature["contract_sha256"],
    }
    return report


def create_app(ledger: CaptureLedger, *, bearer_token: str):
    """Create the optional FastAPI application around a configured trusted ledger."""
    try:
        from fastapi import FastAPI, Header, HTTPException
    except ImportError as exc:
        raise RuntimeError(
            "Capture HTTP service requires the optional 'capture-service' extra"
        ) from exc

    token = _non_empty_string(bearer_token, "bearer_token", 4096)
    if len(token) < 32:
        raise ValueError("capture bearer token must be at least 32 characters")

    app = FastAPI(title="GHOSTCAP trusted capture service", version="0.1.0")

    def authenticate(authorization: str | None) -> None:
        expected = "Bearer " + token
        if not isinstance(authorization, str) or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    def translate_error(exc: Exception) -> None:
        if isinstance(exc, CaptureNotFound):
            raise HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, CaptureConflict):
            raise HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, CaptureValidationError):
            raise HTTPException(status_code=422, detail=str(exc))
        raise HTTPException(status_code=500, detail="capture service internal error")

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "ghostcap-capture"}

    @app.post("/v1/runs")
    def create_run(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.create_run(body.get("contract"))
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/events")
    def append_event(run_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.append_event(run_id, body.get("event"))
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/seal")
    def seal_run(run_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.seal_run(run_id)
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/consume")
    def consume_run(run_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.consume_run(run_id)
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.get("/v1/runs/{run_id}")
    def run_status(run_id: str, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.status(run_id)
        except CaptureServiceError as exc:
            translate_error(exc)

    return app


def _load_private_key(path: Path) -> bytes:
    if not path.is_file():
        raise CaptureValidationError("signing-key file does not exist")
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise CaptureValidationError("signing-key file permissions must be 0600 or stricter")
    if path.stat().st_size > 64 * 1024:
        raise CaptureValidationError("signing-key file exceeds 64 KiB")
    return path.read_bytes()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the standalone GHOSTCAP trace capture/signing service.")
    parser.add_argument("--database", type=Path, default=Path("var/ghostcap-capture.sqlite3"))
    parser.add_argument("--private-key-file", type=Path, default=os.getenv("GHOSTCAP_CAPTURE_SIGNING_KEY_FILE"))
    parser.add_argument("--key-id", default=os.getenv("GHOSTCAP_CAPTURE_KEY_ID"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allow-remote-bind", action="store_true")
    args = parser.parse_args(argv)

    if args.private_key_file is None or args.key_id is None:
        parser.error("set GHOSTCAP_CAPTURE_SIGNING_KEY_FILE and GHOSTCAP_CAPTURE_KEY_ID")
    token = os.getenv("GHOSTCAP_CAPTURE_BEARER_TOKEN")
    if token is None or len(token) < 32:
        parser.error("GHOSTCAP_CAPTURE_BEARER_TOKEN must be set to at least 32 characters")
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
        parser.error("remote bind requires --allow-remote-bind and a TLS/mTLS reverse proxy")
    try:
        from uvicorn import run
        key = _load_private_key(args.private_key_file)
        ledger = CaptureLedger(args.database, private_key_pem=key, key_id=args.key_id)
        app = create_app(ledger, bearer_token=token)
    except (ImportError, CaptureServiceError, ValueError) as exc:
        print(f"ghostcap-capture: {exc}", file=sys.stderr)
        return 2

    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
