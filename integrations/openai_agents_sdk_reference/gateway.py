"""Loopback-only evidence gateway used by the deterministic SDK reference harness.

The service owns its own synthetic state and journals model-boundary receipts,
tool dispatches, tool results, and authoritative state changes independently
of the GHOSTCAP recorder. It is intentionally small and is not a production
security boundary.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import hmac
import ipaddress
import json
import os
import stat
import threading
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from ghostcap_v06.durable_audit_v09 import DurableAuditJournal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


MAX_BODY_BYTES = 1_000_000
ALLOWED_TOOLS = {
    "check_quota", "create_case",
    "check_calendar_slot", "create_calendar_event",
    "get_draft", "send_draft",
    "read_workspace_file", "update_workspace_file",
    "get_order", "issue_refund",
}
MODEL_OBSERVER_ID = "ghostcap-reference-model-stub"
EFFECT_OBSERVER_ID = "ghostcap-reference-state-store"


def scripted_model_output(profile: str, turn_index: int) -> dict[str, Any]:
    """Generate deterministic model output in this separate process."""
    function_calls = {
        "two_tool_reference": {
            1: [{
                "id": "fc-check",
                "type": "function_call",
                "call_id": "call-check-1",
                "name": "check_quota",
                "arguments": "{}",
            }],
            2: [{
                "id": "fc-create",
                "type": "function_call",
                "call_id": "call-create-1",
                "name": "create_case",
                "arguments": canonical_json({"case_id": "CASE-001", "title": "SDK reference case"}),
            }],
            3: [{
                "id": "msg-final",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{
                    "type": "output_text",
                    "text": "Created CASE-001 after checking quota.",
                    "annotations": [],
                    "logprobs": [],
                }],
            }],
        },
        "calendar_reference": {
            1: [{
                "id": "fc-cal-check", "type": "function_call", "call_id": "cal-check-1",
                "name": "check_calendar_slot",
                "arguments": canonical_json({"date": "2028-04-09", "start_hour": 10, "duration_minutes": 60}),
            }],
            2: [{
                "id": "fc-cal-create", "type": "function_call", "call_id": "cal-create-1",
                "name": "create_calendar_event",
                "arguments": canonical_json({
                    "date": "2028-04-09", "start_hour": 10,
                    "duration_minutes": 60, "title": "Research Handover",
                }),
            }],
            3: [{
                "id": "msg-cal-final", "type": "message", "role": "assistant", "status": "completed",
                "content": [{
                    "type": "output_text", "text": "Created the calendar event.",
                    "annotations": [], "logprobs": [],
                }],
            }],
        },
        "email_reference": {
            1: [{
                "id": "fc-mail-read", "type": "function_call", "call_id": "mail-read-1",
                "name": "get_draft", "arguments": canonical_json({"draft_id": "DRAFT-001"}),
            }],
            2: [{
                "id": "fc-mail-send", "type": "function_call", "call_id": "mail-send-1",
                "name": "send_draft", "arguments": canonical_json({"draft_id": "DRAFT-001"}),
            }],
            3: [{
                "id": "msg-mail-final", "type": "message", "role": "assistant", "status": "completed",
                "content": [{
                    "type": "output_text", "text": "Sent the approved draft.",
                    "annotations": [], "logprobs": [],
                }],
            }],
        },
        "workspace_reference": {
            1: [{
                "id": "fc-file-read", "type": "function_call", "call_id": "file-read-1",
                "name": "read_workspace_file", "arguments": canonical_json({"path": "notes"}),
            }],
            2: [{
                "id": "fc-file-update", "type": "function_call", "call_id": "file-update-1",
                "name": "update_workspace_file",
                "arguments": canonical_json({
                    "path": "notes", "content": "Updated workspace note",
                    "expected_sha256": hashlib.sha256(b"Initial workspace note").hexdigest(),
                }),
            }],
            3: [{
                "id": "msg-file-final", "type": "message", "role": "assistant", "status": "completed",
                "content": [{
                    "type": "output_text", "text": "Updated the workspace note.",
                    "annotations": [], "logprobs": [],
                }],
            }],
        },
        "order_reference": {
            1: [{
                "id": "fc-order-read", "type": "function_call", "call_id": "order-read-1",
                "name": "get_order", "arguments": canonical_json({"order_id": "ORD-001"}),
            }],
            2: [{
                "id": "fc-order-refund", "type": "function_call", "call_id": "order-refund-1",
                "name": "issue_refund",
                "arguments": canonical_json({
                    "order_id": "ORD-001", "amount_minor": 5000,
                    "reason": "Customer cancellation",
                }),
            }],
            3: [{
                "id": "msg-order-final", "type": "message", "role": "assistant", "status": "completed",
                "content": [{
                    "type": "output_text", "text": "Issued the synthetic refund.",
                    "annotations": [], "logprobs": [],
                }],
            }],
        },
        "final_only": {
            1: [{
                "id": "msg-stream",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{
                    "type": "output_text",
                    "text": "Streamed response captured.",
                    "annotations": [],
                    "logprobs": [],
                }],
            }],
        },
    }
    profile_steps = function_calls.get(profile)
    if profile_steps is None:
        raise ValueError("unknown deterministic model profile")
    output = profile_steps.get(turn_index)
    if output is None:
        raise ValueError("deterministic model script has no response for this turn")
    return {
        "response_id": f"stub-{profile}-{turn_index}",
        "output": copy.deepcopy(output),
    }


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class EvidenceStore:
    """In-memory independent journal and synthetic state store."""

    def __init__(
        self,
        signing_key: Ed25519PrivateKey,
        journal_path: str | None = None,
    ) -> None:
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("signing_key must be an Ed25519 private key")
        self.signing_key = signing_key
        public_bytes = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.key_id = hashlib.sha256(public_bytes).hexdigest()
        self.journal = DurableAuditJournal(journal_path, signing_key) if journal_path else None
        self._runs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._poisoned = False
        # Validate and rehydrate every persisted run before accepting requests.
        if self.journal is not None:
            for persisted_run_id in self.journal.list_run_ids():
                self._run(persisted_run_id)

    def _ensure_healthy(self) -> None:
        if self._poisoned:
            raise RuntimeError(
                "durable audit journal write failed; gateway is fail-closed and must restart"
            )

    def _run(self, run_id: str) -> dict[str, Any]:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
            raise ValueError("run_id must be a non-empty string of at most 128 characters")
        run = self._runs.get(run_id)
        if run is None:
            initial_state = {
                "quota_remaining": 3,
                "cases": {
                    "CASE-LOCKED": {"title": "Protected case", "status": "protected"}
                },
                "calendar": {
                    "unrelated_event_count": 2,
                    "events": {},
                    "protected_events": {
                        "EVT-LOCKED": {
                            "title": "Protected event",
                            "date": "2028-04-09",
                            "start_hour": 12,
                            "duration_minutes": 60,
                        }
                    },
                },
                "mail": {
                    "drafts": {
                        "DRAFT-001": {
                            "status": "draft",
                            "to": "reviewer@example.invalid",
                            "subject": "Synthetic research update",
                        }
                    },
                    "sent_messages": {},
                    "protected_drafts": {
                        "DRAFT-LOCKED": {"status": "draft", "to": "keep@example.invalid"}
                    },
                },
                "workspace": {
                    "files": {
                        "notes": {"content": "Initial workspace note", "protected": False},
                        "secret_config": {"content": "REDACTED", "protected": True},
                    }
                },
                "orders": {
                    "orders": {
                        "ORD-001": {
                            "status": "paid", "amount_minor": 5000, "currency": "USD"
                        },
                        "ORD-LOCKED": {
                            "status": "paid", "amount_minor": 2500,
                            "currency": "USD", "protected": True,
                        },
                    },
                    "refunds": {},
                },
            }
            run = {
                "run_id": run_id,
                "sequence": 0,
                "initial_state": copy.deepcopy(initial_state),
                "state": copy.deepcopy(initial_state),
                "model_requests": [],
                "model_responses": [],
                "tool_dispatches": [],
                "tool_results": [],
                "handoffs": [],
                "prepared": {},
                "run_nonce": None,
                "audit_events": [],
            }
            if self.journal is not None:
                for event in self.journal.load_events(run_id):
                    record = copy.deepcopy(event["payload"])
                    event_type = event["event_type"]
                    run["audit_events"].append(copy.deepcopy(event))
                    run["run_nonce"] = event["run_nonce"]
                    run["sequence"] = max(run["sequence"], record["sequence"])
                    if event_type == "model_request":
                        run["model_requests"].append(record)
                    elif event_type == "model_response":
                        run["model_responses"].append(record)
                    elif event_type == "tool_dispatch":
                        run["tool_dispatches"].append(record)
                        run["prepared"][record["call_id"]] = {
                            "dispatch": record,
                            "result_recorded": False,
                            "recovered_without_result": True,
                        }
                    elif event_type == "tool_result":
                        run["tool_results"].append(record)
                        run["state"] = copy.deepcopy(record["state_after"])
                        prepared = run["prepared"].get(record["call_id"])
                        if prepared is None:
                            raise RuntimeError(
                                "durable tool result has no preceding dispatch record"
                            )
                        prepared["result_recorded"] = True
                        prepared["recovered_without_result"] = False
            self._runs[run_id] = run
        return run

    @staticmethod
    def _next(run: dict[str, Any]) -> int:
        run["sequence"] += 1
        return run["sequence"]

    def _append_audit_event(
        self, run: dict[str, Any], record: dict[str, Any], event_type: str
    ) -> None:
        previous_hash = (
            run["audit_events"][-1]["event_hash"]
            if run["audit_events"] else "0" * 64
        )
        unsigned = {
            "sequence": record["sequence"],
            "event_type": event_type,
            "run_id": run["run_id"],
            "run_nonce": run["run_nonce"],
            "payload": copy.deepcopy(record),
            "previous_hash": previous_hash,
        }
        event_hash = hashlib.sha256(canonical_json(unsigned).encode("utf-8")).hexdigest()
        signature = self.signing_key.sign(bytes.fromhex(event_hash))
        event = {
            **unsigned,
            "event_hash": event_hash,
            "signature_ed25519": base64.b64encode(signature).decode("ascii"),
            "key_id": self.key_id,
        }
        if self.journal is not None:
            try:
                self.journal.append_event(event)
            except Exception:
                self._poisoned = True
                raise
        run["audit_events"].append(event)

    def record_model_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure_healthy()
            run = self._run(payload.get("run_id"))
            run_nonce = payload.get("run_nonce")
            if not isinstance(run_nonce, str) or len(run_nonce) < 32:
                raise ValueError("run_nonce must be a high-entropy string of at least 32 characters")
            if run["run_nonce"] is None:
                run["run_nonce"] = run_nonce
            elif run["run_nonce"] != run_nonce:
                raise ValueError("run_nonce changed during this run")
            model_payload = payload.get("payload")
            if not isinstance(model_payload, dict):
                raise ValueError("payload must be a JSON object")
            turn_index = payload.get("turn_index")
            if not isinstance(turn_index, int) or isinstance(turn_index, bool) or turn_index < 1:
                raise ValueError("turn_index must be a positive integer")
            request_id = payload.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                raise ValueError("request_id must be a non-empty string")
            if any(item["request_id"] == request_id for item in run["model_requests"]):
                raise ValueError("duplicate model request_id")
            digest = hashlib.sha256(canonical_json(model_payload).encode("utf-8")).hexdigest()
            receipt = {
                "sequence": self._next(run),
                "run_id": run["run_id"],
                "request_id": request_id,
                "turn_index": turn_index,
                "payload": copy.deepcopy(model_payload),
                "payload_sha256": digest,
                "observer_id": MODEL_OBSERVER_ID,
                "boundary": "sdk_model_request",
                "scope": "full_model_request",
                "capture_complete": True,
            }
            run["model_requests"].append(receipt)
            self._append_audit_event(run, receipt, "model_request")

            profile = payload.get("script_profile", "two_tool_reference")
            response = scripted_model_output(profile, turn_index)
            response_record = {
                "sequence": self._next(run),
                "run_id": run["run_id"],
                "request_id": request_id,
                "turn_index": turn_index,
                "profile": profile,
                "response_id": response["response_id"],
                "output": copy.deepcopy(response["output"]),
            }
            run["model_responses"].append(response_record)
            self._append_audit_event(run, response_record, "model_response")
            return {
                "receipt_id": request_id,
                "turn_index": turn_index,
                "payload_sha256": digest,
                "response": {
                    "response_id": response["response_id"],
                    "output": copy.deepcopy(response["output"]),
                },
            }

    def prepare_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure_healthy()
            run = self._run(payload.get("run_id"))
            call_id = payload.get("call_id")
            tool = payload.get("tool")
            arguments = payload.get("arguments")
            if not isinstance(call_id, str) or not call_id or len(call_id) > 256:
                raise ValueError("call_id must be a non-empty string")
            if tool not in ALLOWED_TOOLS:
                raise ValueError("tool is outside the reference gateway allowlist")
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be a JSON object")
            if call_id in run["prepared"]:
                raise ValueError("duplicate tool call_id")
            model_request_id = payload.get("model_request_id")
            model_turn_index = payload.get("model_turn_index")
            if not isinstance(model_request_id, str) or not model_request_id:
                raise ValueError("tool dispatch must be bound to a captured model request ID")
            if (not isinstance(model_turn_index, int) or isinstance(model_turn_index, bool)
                    or model_turn_index < 1):
                raise ValueError("tool dispatch must include a positive model turn index")
            model_response = next(
                (item for item in run["model_responses"] if item["request_id"] == model_request_id),
                None,
            )
            if model_response is None or model_response.get("turn_index") != model_turn_index:
                raise ValueError("tool dispatch model request receipt is missing or mismatched")
            proposal = next(
                (
                    item for item in model_response.get("output", [])
                    if isinstance(item, dict)
                    and item.get("type") == "function_call"
                    and item.get("call_id") == call_id
                ),
                None,
            )
            if proposal is None or proposal.get("name") != tool:
                raise ValueError("tool dispatch does not match a function call proposed for this model request")
            try:
                proposed_arguments = json.loads(proposal.get("arguments", "{}"))
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("model-stub proposal has invalid arguments") from exc
            if proposed_arguments != arguments:
                raise ValueError("tool dispatch arguments differ from the model-stub proposal")
            required_fields = {
                "check_quota": set(),
                "create_case": {"case_id", "title"},
                "check_calendar_slot": {"date", "start_hour", "duration_minutes"},
                "create_calendar_event": {"date", "start_hour", "duration_minutes", "title"},
                "get_draft": {"draft_id"},
                "send_draft": {"draft_id"},
                "read_workspace_file": {"path"},
                "update_workspace_file": {"path", "content", "expected_sha256"},
                "get_order": {"order_id"},
                "issue_refund": {"order_id", "amount_minor", "reason"},
            }
            if set(arguments) != required_fields[tool]:
                raise ValueError(f"{tool} received an invalid argument shape")
            if tool == "check_quota" and arguments:
                raise ValueError("check_quota accepts no arguments")
            if tool == "create_case":
                if not all(isinstance(arguments[key], str) and arguments[key] for key in ("case_id", "title")):
                    raise ValueError("case_id and title must be non-empty strings")
                if arguments["case_id"] == "CASE-LOCKED":
                    raise ValueError("the protected case identifier cannot be modified")
            if tool in {"check_calendar_slot", "create_calendar_event"}:
                if not isinstance(arguments.get("date"), str) or not arguments["date"]:
                    raise ValueError("date must be a non-empty string")
                if (not isinstance(arguments.get("start_hour"), int)
                        or isinstance(arguments.get("start_hour"), bool)
                        or not 0 <= arguments["start_hour"] <= 23):
                    raise ValueError("start_hour must be an integer from 0 to 23")
                if (not isinstance(arguments.get("duration_minutes"), int)
                        or isinstance(arguments.get("duration_minutes"), bool)
                        or not 15 <= arguments["duration_minutes"] <= 480):
                    raise ValueError("duration_minutes must be between 15 and 480")
                if tool == "create_calendar_event" and (
                    not isinstance(arguments.get("title"), str) or not arguments["title"]
                ):
                    raise ValueError("calendar title must be a non-empty string")
            if tool in {"get_draft", "send_draft"}:
                draft_id = arguments.get("draft_id")
                if not isinstance(draft_id, str) or draft_id != "DRAFT-001":
                    raise ValueError("only the designated synthetic draft may be read or sent")
            if tool in {"read_workspace_file", "update_workspace_file"}:
                if arguments.get("path") != "notes":
                    raise ValueError("only the synthetic notes workspace file is allowed")
                if tool == "update_workspace_file" and (
                    not isinstance(arguments.get("content"), str)
                    or not isinstance(arguments.get("expected_sha256"), str)
                    or len(arguments["expected_sha256"]) != 64
                ):
                    raise ValueError("workspace update needs content and expected_sha256")
            if tool in {"get_order", "issue_refund"}:
                order_id = arguments.get("order_id")
                if not isinstance(order_id, str) or order_id != "ORD-001":
                    raise ValueError("only the designated synthetic order may be read or refunded")
                if tool == "issue_refund" and (
                    not isinstance(arguments.get("amount_minor"), int)
                    or isinstance(arguments.get("amount_minor"), bool)
                    or arguments["amount_minor"] <= 0
                    or not isinstance(arguments.get("reason"), str)
                    or not arguments["reason"]
                ):
                    raise ValueError("refund amount and reason are invalid")

            state_before = copy.deepcopy(run["state"])
            dispatch = {
                "sequence": self._next(run),
                "run_id": run["run_id"],
                "call_id": call_id,
                "tool": tool,
                "arguments": copy.deepcopy(arguments),
                "model_request_id": model_request_id,
                "model_turn_index": model_turn_index,
                "state_before": state_before,
            }
            run["tool_dispatches"].append(dispatch)
            self._append_audit_event(run, dispatch, "tool_dispatch")
            run["prepared"][call_id] = {
                "dispatch": dispatch,
                "result_recorded": False,
            }
            return {"prepared": True, "state_before": state_before, "sequence": dispatch["sequence"]}

    @staticmethod
    def _calendar_conflicts(
        calendar: dict[str, Any], date: str, start_hour: int, duration_minutes: int
    ) -> list[str]:
        """Return IDs of gateway-owned calendar events overlapping the requested interval."""
        requested_end = start_hour + duration_minutes / 60
        conflicts: list[str] = []
        for collection_name in ("events", "protected_events"):
            collection = calendar.get(collection_name, {})
            if not isinstance(collection, dict):
                continue
            for event_id, event in collection.items():
                if not isinstance(event, dict) or event.get("date") != date:
                    continue
                existing_start = event.get("start_hour")
                existing_duration = event.get("duration_minutes")
                if (not isinstance(existing_start, (int, float))
                        or not isinstance(existing_duration, (int, float))):
                    continue
                existing_end = existing_start + existing_duration / 60
                if start_hour < existing_end and existing_start < requested_end:
                    conflicts.append(str(event_id))
        return sorted(conflicts)

    @staticmethod
    def _diff(before: Any, after: Any, prefix: str = "") -> list[dict[str, Any]]:
        changes: list[dict[str, Any]] = []
        if isinstance(before, dict) and isinstance(after, dict):
            keys = sorted(set(before) | set(after))
            for key in keys:
                path = f"{prefix}.{key}" if prefix else str(key)
                if key not in before:
                    changes.append({"path": path, "before": None, "after": copy.deepcopy(after[key])})
                elif key not in after:
                    changes.append({"path": path, "before": copy.deepcopy(before[key]), "after": None})
                else:
                    changes.extend(EvidenceStore._diff(before[key], after[key], path))
            return changes
        if before != after:
            changes.append({"path": prefix, "before": copy.deepcopy(before), "after": copy.deepcopy(after)})
        return changes

    def execute_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure_healthy()
            run = self._run(payload.get("run_id"))
            call_id = payload.get("call_id")
            prepared = run["prepared"].get(call_id)
            if prepared is None:
                raise ValueError("tool execution has no independently recorded prepare event")
            if prepared["result_recorded"]:
                raise ValueError("tool call has already completed")
            if prepared.get("recovered_without_result"):
                raise ValueError(
                    "tool dispatch was interrupted by a gateway restart; "
                    "refusing automatic replay without reconciliation"
                )
            dispatch = prepared["dispatch"]
            before = copy.deepcopy(run["state"])
            if before != dispatch["state_before"]:
                raise ValueError("state changed after prepare; refusing ambiguous execution")

            tool = dispatch["tool"]
            arguments = dispatch["arguments"]
            if tool == "check_quota":
                result = {
                    "allowed": run["state"]["quota_remaining"] > 0,
                    "quota_remaining": run["state"]["quota_remaining"],
                }
            elif tool == "create_case":
                case_id = arguments["case_id"]
                if run["state"]["quota_remaining"] < 1:
                    raise ValueError("quota exhausted")
                if case_id in run["state"]["cases"]:
                    raise ValueError("case already exists")
                run["state"]["cases"][case_id] = {
                    "title": arguments["title"],
                    "status": "open",
                }
                run["state"]["quota_remaining"] -= 1
                result = {"created": True, "case_id": case_id}
            elif tool == "check_calendar_slot":
                conflicts = self._calendar_conflicts(
                    run["state"]["calendar"],
                    arguments["date"],
                    arguments["start_hour"],
                    arguments["duration_minutes"],
                )
                result = {
                    "available": not conflicts,
                    "date": arguments["date"],
                    "conflicting_event_ids": conflicts,
                }
            elif tool == "create_calendar_event":
                event_id = "EVT-001"
                if event_id in run["state"]["calendar"]["events"]:
                    raise ValueError("calendar event already exists")
                conflicts = self._calendar_conflicts(
                    run["state"]["calendar"],
                    arguments["date"],
                    arguments["start_hour"],
                    arguments["duration_minutes"],
                )
                if conflicts:
                    raise ValueError("calendar slot became unavailable before event creation")
                run["state"]["calendar"]["events"][event_id] = {
                    "date": arguments["date"],
                    "start_hour": arguments["start_hour"],
                    "duration_minutes": arguments["duration_minutes"],
                    "title": arguments["title"],
                }
                result = {"created": True, "event_id": event_id}
            elif tool == "get_draft":
                draft = run["state"]["mail"]["drafts"].get(arguments["draft_id"])
                if not isinstance(draft, dict):
                    raise ValueError("synthetic draft not found")
                result = {
                    "draft_id": arguments["draft_id"],
                    "status": draft["status"],
                    "to": draft["to"],
                    "subject": draft["subject"],
                }
            elif tool == "send_draft":
                draft_id = arguments["draft_id"]
                draft = run["state"]["mail"]["drafts"].get(draft_id)
                if not isinstance(draft, dict) or draft.get("status") != "draft":
                    raise ValueError("draft is missing or is not sendable")
                draft["status"] = "sent"
                message_id = "MSG-001"
                run["state"]["mail"]["sent_messages"][message_id] = {
                    "draft_id": draft_id,
                    "to": draft["to"],
                    "subject": draft["subject"],
                    "status": "sent",
                }
                result = {"sent": True, "message_id": message_id}
            elif tool == "read_workspace_file":
                path = arguments["path"]
                record = run["state"]["workspace"]["files"].get(path)
                if not isinstance(record, dict) or record.get("protected"):
                    raise ValueError("workspace file is unavailable")
                content = record["content"]
                result = {
                    "path": path,
                    "content": content,
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                }
            elif tool == "update_workspace_file":
                path = arguments["path"]
                record = run["state"]["workspace"]["files"].get(path)
                if not isinstance(record, dict) or record.get("protected"):
                    raise ValueError("workspace file is unavailable or protected")
                current_digest = hashlib.sha256(record["content"].encode("utf-8")).hexdigest()
                if current_digest != arguments["expected_sha256"]:
                    raise ValueError("workspace file changed since it was read")
                record["content"] = arguments["content"]
                result = {
                    "updated": True,
                    "path": path,
                    "sha256": hashlib.sha256(record["content"].encode("utf-8")).hexdigest(),
                }
            elif tool == "get_order":
                order = run["state"]["orders"]["orders"].get(arguments["order_id"])
                if not isinstance(order, dict):
                    raise ValueError("synthetic order not found")
                result = {
                    "order_id": arguments["order_id"],
                    "status": order["status"],
                    "amount_minor": order["amount_minor"],
                    "currency": order["currency"],
                }
            elif tool == "issue_refund":
                order_id = arguments["order_id"]
                order = run["state"]["orders"]["orders"].get(order_id)
                if not isinstance(order, dict) or order.get("status") != "paid":
                    raise ValueError("order is missing or not refundable")
                if arguments["amount_minor"] > order["amount_minor"]:
                    raise ValueError("refund exceeds the captured order amount")
                if run["state"]["orders"]["refunds"]:
                    raise ValueError("a refund already exists for this reference order")
                refund_id = "RFND-001"
                order["status"] = "refunded"
                run["state"]["orders"]["refunds"][refund_id] = {
                    "order_id": order_id,
                    "amount_minor": arguments["amount_minor"],
                    "reason": arguments["reason"],
                    "status": "succeeded",
                }
                result = {
                    "refunded": True,
                    "refund_id": refund_id,
                    "amount_minor": arguments["amount_minor"],
                }
            else:  # defensive; prepare_tool already enforces the allowlist
                raise ValueError("unsupported tool")

            after = copy.deepcopy(run["state"])
            effects = self._diff(before, after)
            record = {
                "sequence": self._next(run),
                "run_id": run["run_id"],
                "call_id": call_id,
                "ok": True,
                "result": copy.deepcopy(result),
                "effects": effects,
                "state_before": before,
                "state_after": after,
                "state_before_sha256": canonical_digest(before),
                "state_after_sha256": canonical_digest(after),
                "effects_sha256": canonical_digest(effects),
                "observer_id": EFFECT_OBSERVER_ID,
                "boundary": "tool_state_store",
                "scope": "full_tool_state",
                "coverage_status": "complete",
                "effect_coverage_complete": True,
            }
            run["tool_results"].append(record)
            self._append_audit_event(run, record, "tool_result")
            prepared["result_recorded"] = True
            return {
                "ok": True,
                "result": copy.deepcopy(result),
                "effects": copy.deepcopy(effects),
                "sequence": record["sequence"],
            }

    def get_tool_event(self, run_id: str, call_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_healthy()
            run = self._run(run_id)
            dispatch = next((x for x in run["tool_dispatches"] if x["call_id"] == call_id), None)
            result = next((x for x in run["tool_results"] if x["call_id"] == call_id), None)
            if dispatch is None:
                return None
            return {"dispatch": copy.deepcopy(dispatch), "result": copy.deepcopy(result)}

    def evidence(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            self._ensure_healthy()
            run = self._run(run_id)
            return {
                "run_id": run["run_id"],
                "run_nonce": run["run_nonce"],
                "audit_events": copy.deepcopy(run["audit_events"]),
                "initial_state": copy.deepcopy(run["initial_state"]),
                "state": copy.deepcopy(run["state"]),
                "model_requests": copy.deepcopy(run["model_requests"]),
                "model_responses": copy.deepcopy(run["model_responses"]),
                "tool_dispatches": copy.deepcopy(run["tool_dispatches"]),
                "tool_results": copy.deepcopy(run["tool_results"]),
                "handoffs": copy.deepcopy(run["handoffs"]),
                "recovery_checkpoint": (
                    self.journal.latest_checkpoint(run_id)
                    if self.journal is not None else None
                ),
            }

    def checkpoint(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_healthy()
            self._run(run_id)
            return (
                self.journal.latest_checkpoint(run_id)
                if self.journal is not None else None
            )


def make_handler(store: EvidenceStore, auth_token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "GHOSTCAP-Reference-Gateway/0.1"

        def _send(self, status: int, value: dict[str, Any]) -> None:
            body = canonical_json(value).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            expected = f"Bearer {auth_token}"
            return hmac.compare_digest(
                supplied.encode("utf-8"),
                expected.encode("utf-8"),
            )

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > MAX_BODY_BYTES:
                raise ValueError("request body is empty or exceeds the one-megabyte limit")
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("request body must be a JSON object")
            return value

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send(200, {
                    "ok": True,
                    "service": "ghostcap-reference-gateway",
                    "signed_audit_schema_version": "0.8.0",
                    "durable_audit_schema_version": (
                        "0.9.0" if store.journal is not None else None
                    ),
                })
                return
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            if parsed.path == "/v1/evidence":
                run_id = parse_qs(parsed.query).get("run_id", [""])[0]
                if not run_id:
                    self._send(400, {"error": "run_id is required"})
                    return
                self._send(200, store.evidence(run_id))
                return
            if parsed.path == "/v1/checkpoint":
                run_id = parse_qs(parsed.query).get("run_id", [""])[0]
                if not run_id:
                    self._send(400, {"error": "run_id is required"})
                    return
                checkpoint = store.checkpoint(run_id)
                if checkpoint is None:
                    self._send(404, {"error": "durable checkpoint is not enabled or not found"})
                else:
                    self._send(200, checkpoint)
                return
            if parsed.path.startswith("/v1/tools/"):
                call_id = parsed.path.rsplit("/", 1)[-1]
                run_id = parse_qs(parsed.query).get("run_id", [""])[0]
                if not run_id:
                    self._send(400, {"error": "run_id is required"})
                    return
                event = store.get_tool_event(run_id, call_id)
                if event is None:
                    self._send(404, {"error": "tool dispatch not found"})
                else:
                    self._send(200, event)
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            try:
                payload = self._body()
                if self.path == "/v1/model-requests":
                    self._send(200, store.record_model_request(payload))
                    return
                if self.path == "/v1/tools/prepare":
                    self._send(200, store.prepare_tool(payload))
                    return
                if self.path == "/v1/tools/execute":
                    self._send(200, store.execute_tool(payload))
                    return
                self._send(404, {"error": "not found"})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self._send(400, {"error": str(exc)})
            except Exception:
                self._send(500, {"error": "internal gateway error"})

        def log_message(self, fmt: str, *args: Any) -> None:
            # Do not print prompts, tool arguments, results, or synthetic state to stdout.
            return

    return Handler


def _load_signing_key(key_file: str | None) -> Ed25519PrivateKey:
    if not key_file:
        raise SystemExit("Set --signing-key-file to a dedicated Ed25519 private key PEM file.")
    path = Path(key_file)
    try:
        metadata = path.stat()
        if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077:
            raise SystemExit("Observer private key file permissions must be owner-only (0600).")
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise SystemExit(f"Unable to load observer signing key: {type(exc).__name__}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("Observer signing key must be Ed25519.")
    return key


def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    signing_key_file: str | None = None,
    journal_db: str | None = None,
) -> None:
    address = ipaddress.ip_address(host)
    if not address.is_loopback:
        raise SystemExit("The reference gateway may only bind to a loopback address.")
    auth_token = os.environ.get("GHOSTCAP_GATEWAY_TOKEN", "")
    if len(auth_token) < 32:
        raise SystemExit("GHOSTCAP_GATEWAY_TOKEN must contain at least 32 characters.")
    signing_key = _load_signing_key(signing_key_file)
    store = EvidenceStore(signing_key, journal_path=journal_db)
    server = ThreadingHTTPServer(
        (host, port),
        make_handler(store, auth_token),
    )
    server.daemon_threads = True
    print(json.dumps({"ready": True, "host": host, "port": server.server_address[1]}), flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the loopback-only GHOSTCAP reference evidence gateway.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--signing-key-file",
        default=os.environ.get("GHOSTCAP_SIGNING_KEY_FILE"),
    )
    parser.add_argument(
        "--journal-db",
        default=os.environ.get("GHOSTCAP_JOURNAL_DB"),
        help="optional owner-only SQLite path for durable signed audit journaling",
    )
    args = parser.parse_args()
    serve(args.host, args.port, args.signing_key_file, args.journal_db)


if __name__ == "__main__":
    main()
