"""Loopback-only evidence gateway used by the deterministic SDK reference harness.

The service owns its own synthetic state and journals model-boundary receipts,
tool dispatches, tool results, and authoritative state changes independently
of the GHOSTCAP recorder. It is intentionally small and is not a production
security boundary.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


MAX_BODY_BYTES = 1_000_000
ALLOWED_TOOLS = {"check_quota", "create_case", "apply_workflow_action"}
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
    workflow_profiles = {
        "workflow_calendar": {
            "call_id": "call-calendar-001",
            "arguments": {
                "workflow": "calendar",
                "record_id": "EVENT-001",
                "value_json": canonical_json({"title": "Synthetic planning review", "starts_at": "2027-01-05T10:00:00Z"}),
            },
            "final_text": "Calendar event created in the isolated test store.",
        },
        "workflow_email": {
            "call_id": "call-email-001",
            "arguments": {
                "workflow": "email",
                "record_id": "MESSAGE-001",
                "value_json": canonical_json({
                    "recipient": "reviewer@example.test",
                    "subject": "Synthetic delivery notice",
                    "body": "This message exists only in the isolated test store.",
                }),
            },
            "final_text": "Synthetic email record created in the isolated test store.",
        },
        "workflow_workspace": {
            "call_id": "call-workspace-001",
            "arguments": {
                "workflow": "workspace",
                "record_id": "FILE-001",
                "value_json": canonical_json({"content": "Synthetic workspace document."}),
            },
            "final_text": "Workspace file created in the isolated test store.",
        },
        "workflow_orders": {
            "call_id": "call-order-001",
            "arguments": {
                "workflow": "orders",
                "record_id": "ORDER-001",
                "value_json": canonical_json({"status": "shipped"}),
            },
            "final_text": "Order record updated in the isolated test store.",
        },
    }
    if profile in workflow_profiles:
        workflow = workflow_profiles[profile]
        function_calls[profile] = {
            1: [{
                "id": f"fc-{profile}",
                "type": "function_call",
                "call_id": workflow["call_id"],
                "name": "apply_workflow_action",
                "arguments": canonical_json(workflow["arguments"]),
            }],
            2: [{
                "id": f"msg-{profile}",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{
                    "type": "output_text",
                    "text": workflow["final_text"],
                    "annotations": [],
                    "logprobs": [],
                }],
            }],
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

    def __init__(self) -> None:
        self._runs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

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
                "workflows": {
                    "calendar": {
                        "events": {
                            "EVENT-LOCKED": {"title": "Protected event", "status": "protected"}
                        }
                    },
                    "email": {
                        "sent_messages": {
                            "MESSAGE-LOCKED": {"subject": "Protected message", "status": "protected"}
                        }
                    },
                    "workspace": {
                        "files": {
                            "FILE-LOCKED": {"content": "Protected file", "status": "protected"}
                        }
                    },
                    "orders": {
                        "records": {
                            "ORDER-LOCKED": {"status": "protected"}
                        }
                    },
                },
            }
            run = {
                "run_id": run_id,
                "sequence": 0,
                "initial_state": initial_state,
                "state": copy.deepcopy(initial_state),
                "model_requests": [],
                "model_responses": [],
                "tool_dispatches": [],
                "tool_results": [],
                "handoffs": [],
                "prepared": {},
            }
            self._runs[run_id] = run
        return run

    @staticmethod
    def _next(run: dict[str, Any]) -> int:
        run["sequence"] += 1
        return run["sequence"]

    def record_model_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            run = self._run(payload.get("run_id"))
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
            if tool == "check_quota" and arguments:
                raise ValueError("check_quota accepts no arguments")
            if tool == "create_case":
                if set(arguments) != {"case_id", "title"}:
                    raise ValueError("create_case requires exactly case_id and title")
                if not all(isinstance(arguments[key], str) and arguments[key] for key in ("case_id", "title")):
                    raise ValueError("case_id and title must be non-empty strings")
                if arguments["case_id"] == "CASE-LOCKED":
                    raise ValueError("the protected case identifier cannot be modified")
            if tool == "apply_workflow_action":
                if set(arguments) != {"workflow", "record_id", "value"}:
                    raise ValueError("apply_workflow_action requires workflow, record_id, and value")
                workflow = arguments["workflow"]
                record_id = arguments["record_id"]
                value = arguments["value"]
                value_fields = {
                    "calendar": {"title", "starts_at"},
                    "email": {"recipient", "subject", "body"},
                    "workspace": {"content"},
                    "orders": {"status"},
                }
                if workflow not in value_fields:
                    raise ValueError("workflow is outside the reference fixture allowlist")
                if not isinstance(record_id, str) or not record_id or len(record_id) > 128:
                    raise ValueError("record_id must be a non-empty string of at most 128 characters")
                if any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in record_id):
                    raise ValueError("record_id contains unsupported characters")
                if not isinstance(value, dict) or set(value) != value_fields[workflow]:
                    raise ValueError("workflow value does not match its required field set")
                if not all(isinstance(item, str) and item for item in value.values()):
                    raise ValueError("workflow value fields must be non-empty strings")
                protected_ids = {
                    "calendar": "EVENT-LOCKED",
                    "email": "MESSAGE-LOCKED",
                    "workspace": "FILE-LOCKED",
                    "orders": "ORDER-LOCKED",
                }
                if record_id == protected_ids[workflow]:
                    raise ValueError("protected workflow records cannot be modified")
                if workflow == "orders" and value["status"] not in {"processing", "shipped", "cancelled"}:
                    raise ValueError("unsupported order status")

            state_before = copy.deepcopy(run["state"])
            dispatch = {
                "sequence": self._next(run),
                "run_id": run["run_id"],
                "call_id": call_id,
                "tool": tool,
                "arguments": copy.deepcopy(arguments),
                "state_before": state_before,
            }
            run["tool_dispatches"].append(dispatch)
            run["prepared"][call_id] = {
                "dispatch": dispatch,
                "result_recorded": False,
            }
            return {"prepared": True, "state_before": state_before, "sequence": dispatch["sequence"]}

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
            run = self._run(payload.get("run_id"))
            call_id = payload.get("call_id")
            prepared = run["prepared"].get(call_id)
            if prepared is None:
                raise ValueError("tool execution has no independently recorded prepare event")
            if prepared["result_recorded"]:
                raise ValueError("tool call has already completed")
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
            elif tool == "apply_workflow_action":
                workflow = arguments["workflow"]
                record_id = arguments["record_id"]
                collection_keys = {
                    "calendar": "events",
                    "email": "sent_messages",
                    "workspace": "files",
                    "orders": "records",
                }
                collection = run["state"]["workflows"][workflow][collection_keys[workflow]]
                if record_id in collection:
                    raise ValueError("workflow record already exists")
                collection[record_id] = copy.deepcopy(arguments["value"])
                result = {
                    "applied": True,
                    "workflow": workflow,
                    "record_id": record_id,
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
            prepared["result_recorded"] = True
            return {
                "ok": True,
                "result": copy.deepcopy(result),
                "effects": copy.deepcopy(effects),
                "sequence": record["sequence"],
            }

    def get_tool_event(self, run_id: str, call_id: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._run(run_id)
            dispatch = next((x for x in run["tool_dispatches"] if x["call_id"] == call_id), None)
            result = next((x for x in run["tool_results"] if x["call_id"] == call_id), None)
            if dispatch is None:
                return None
            return {"dispatch": copy.deepcopy(dispatch), "result": copy.deepcopy(result)}

    def evidence(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._run(run_id)
            return {
                "run_id": run["run_id"],
                "initial_state": copy.deepcopy(run["initial_state"]),
                "state": copy.deepcopy(run["state"]),
                "model_requests": copy.deepcopy(run["model_requests"]),
                "model_responses": copy.deepcopy(run["model_responses"]),
                "tool_dispatches": copy.deepcopy(run["tool_dispatches"]),
                "tool_results": copy.deepcopy(run["tool_results"]),
                "handoffs": copy.deepcopy(run["handoffs"]),
            }


def make_handler(store: EvidenceStore):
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
                self._send(200, {"ok": True, "service": "ghostcap-reference-gateway"})
                return
            if parsed.path == "/v1/evidence":
                run_id = parse_qs(parsed.query).get("run_id", [""])[0]
                if not run_id:
                    self._send(400, {"error": "run_id is required"})
                    return
                self._send(200, store.evidence(run_id))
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


def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: str = "ghostcap_reference.sqlite3",
) -> None:
    address = ipaddress.ip_address(host)
    if not address.is_loopback:
        raise SystemExit("The reference gateway may only bind to a loopback address.")
    # Import after gateway definitions to avoid a module cycle. SQLite is a
    # durable local journal, not a separate host or administrator trust domain.
    from .sqlite_store import SQLiteEvidenceStore

    store = SQLiteEvidenceStore(db_path)
    server = ThreadingHTTPServer((host, port), make_handler(store))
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
        "--db",
        default="ghostcap_reference.sqlite3",
        help="persistent SQLite evidence database path",
    )
    args = parser.parse_args()
    serve(args.host, args.port, args.db)


if __name__ == "__main__":
    main()
