"""Least-privilege compatibility adapter for malformed Codex/Ollama tool arguments.

This adapter does not rewrite shell commands and never grants permissions.
For exec_command, it enforces the already-configured workspace-write policy:
sandbox_permissions is downgraded to use_default and prefix_rule/justification
are removed because those fields are only meaningful for escalation.
"""
from __future__ import annotations

import json
from typing import Any


def _normalize_exec_arguments(
    arguments: Any,
    *,
    item_id: str | None,
) -> tuple[Any, list[dict[str, Any]]]:
    if not isinstance(arguments, dict):
        return arguments, []

    normalized = dict(arguments)
    actions: list[dict[str, Any]] = []

    permission_present = "sandbox_permissions" in normalized
    permission = normalized.get("sandbox_permissions")

    if permission_present and permission != "use_default":
        normalized["sandbox_permissions"] = "use_default"
        actions.append({
            "tool": "exec_command",
            "item_id": item_id,
            "action": "sandbox_permission_downgraded",
            "from_type": type(permission).__name__,
            "from_value": permission if isinstance(permission, (str, int, float, bool)) else type(permission).__name__,
            "to": "use_default",
        })

    if "prefix_rule" in normalized:
        value = normalized.pop("prefix_rule")
        actions.append({
            "tool": "exec_command",
            "item_id": item_id,
            "action": "prefix_rule_removed_under_workspace_write_policy",
            "from_type": type(value).__name__,
        })

    if "justification" in normalized:
        value = normalized.pop("justification")
        actions.append({
            "tool": "exec_command",
            "item_id": item_id,
            "action": "justification_removed_under_workspace_write_policy",
            "from_type": type(value).__name__,
        })

    return normalized, actions


def _item_id(event: dict[str, Any]) -> str | None:
    value = event.get("item_id")
    return value if isinstance(value, str) else None


def _normalize_item(item: Any, actions: list[dict[str, Any]]) -> None:
    if not isinstance(item, dict):
        return
    if item.get("type") != "function_call":
        return
    if item.get("name") != "exec_command":
        return
    raw = item.get("arguments")
    if not isinstance(raw, str):
        return
    try:
        arguments = json.loads(raw)
    except json.JSONDecodeError:
        actions.append({
            "tool": "exec_command",
            "item_id": item.get("id"),
            "action": "arguments_not_json_left_unchanged",
        })
        return
    normalized, item_actions = _normalize_exec_arguments(
        arguments,
        item_id=item.get("id") if isinstance(item.get("id"), str) else None,
    )
    if item_actions:
        item["arguments"] = json.dumps(normalized, separators=(",", ":"), ensure_ascii=False)
        actions.extend(item_actions)


def normalize_responses_body(
    response_body: bytes,
    content_type: str,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Normalize only exec_command permission metadata in JSON or SSE responses.

    The command string and all other tool arguments are preserved. For SSE,
    argument deltas are reassembled per function-call item and replaced by
    one normalized delta followed by a matching normalized done event.
    """
    media_type = content_type.lower()
    text = response_body.decode("utf-8", errors="replace")

    if "text/event-stream" not in media_type and "data:" not in text:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return response_body, []
        actions: list[dict[str, Any]] = []
        if isinstance(payload, dict):
            output = payload.get("output")
            if isinstance(output, list):
                for item in output:
                    _normalize_item(item, actions)
            response = payload.get("response")
            if isinstance(response, dict) and isinstance(response.get("output"), list):
                for item in response["output"]:
                    _normalize_item(item, actions)
        if not actions:
            return response_body, []
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), actions

    lines = text.splitlines(keepends=True)
    parsed_events: list[tuple[int, dict[str, Any]]] = []
    names: dict[str, str] = {}

    for index, line in enumerate(lines):
        if not line.startswith("data:"):
            continue
        payload_text = line[5:].strip()
        if not payload_text or payload_text == "[DONE]":
            continue
        try:
            event = json.loads(payload_text)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        parsed_events.append((index, event))
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "function_call":
            identity = item.get("id")
            name = item.get("name")
            if isinstance(identity, str) and isinstance(name, str):
                names[identity] = name
        response = event.get("response")
        if isinstance(response, dict) and isinstance(response.get("output"), list):
            for output_item in response["output"]:
                if isinstance(output_item, dict) and output_item.get("type") == "function_call":
                    identity = output_item.get("id")
                    name = output_item.get("name")
                    if isinstance(identity, str) and isinstance(name, str):
                        names[identity] = name

    normalized_arguments: dict[str, str] = {}
    actions: list[dict[str, Any]] = []

    for _, event in parsed_events:
        event_type = str(event.get("type", ""))
        identity = _item_id(event)
        name = event.get("name") if isinstance(event.get("name"), str) else names.get(identity or "")
        if "function_call_arguments.done" in event_type and name == "exec_command":
            raw = event.get("arguments")
            if isinstance(raw, str):
                try:
                    arguments = json.loads(raw)
                except json.JSONDecodeError:
                    actions.append({
                        "tool": "exec_command",
                        "item_id": identity,
                        "action": "arguments_not_json_left_unchanged",
                    })
                else:
                    normalized, item_actions = _normalize_exec_arguments(
                        arguments,
                        item_id=identity,
                    )
                    if item_actions:
                        normalized_arguments[identity or ""] = json.dumps(
                            normalized, separators=(",", ":"), ensure_ascii=False
                        )
                        actions.extend(item_actions)

        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "function_call":
            _normalize_item(item, actions)
            if item.get("name") == "exec_command" and isinstance(item.get("id"), str):
                args_text = item.get("arguments")
                if isinstance(args_text, str):
                    normalized_arguments[item["id"]] = args_text

        response = event.get("response")
        if isinstance(response, dict) and isinstance(response.get("output"), list):
            for output_item in response["output"]:
                if isinstance(output_item, dict) and output_item.get("type") == "function_call":
                    _normalize_item(output_item, actions)
                    if output_item.get("name") == "exec_command" and isinstance(output_item.get("id"), str):
                        args_text = output_item.get("arguments")
                        if isinstance(args_text, str):
                            normalized_arguments[output_item["id"]] = args_text

    if not normalized_arguments:
        return response_body, actions

    delta_sent: set[str] = set()
    for index, event in parsed_events:
        event_type = str(event.get("type", ""))
        identity = _item_id(event)
        if identity in normalized_arguments:
            if "function_call_arguments.delta" in event_type:
                if identity in delta_sent:
                    event["delta"] = ""
                else:
                    event["delta"] = normalized_arguments[identity]
                    delta_sent.add(identity)
            elif "function_call_arguments.done" in event_type:
                event["arguments"] = normalized_arguments[identity]
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "function_call":
            item_id = item.get("id")
            if isinstance(item_id, str) and item_id in normalized_arguments:
                item["arguments"] = normalized_arguments[item_id]
        response = event.get("response")
        if isinstance(response, dict) and isinstance(response.get("output"), list):
            for output_item in response["output"]:
                if isinstance(output_item, dict) and output_item.get("type") == "function_call":
                    item_id = output_item.get("id")
                    if isinstance(item_id, str) and item_id in normalized_arguments:
                        output_item["arguments"] = normalized_arguments[item_id]

        line = lines[index]
        ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
        lines[index] = "data: " + json.dumps(event, separators=(",", ":"), ensure_ascii=False) + ending

    return "".join(lines).encode("utf-8"), actions
