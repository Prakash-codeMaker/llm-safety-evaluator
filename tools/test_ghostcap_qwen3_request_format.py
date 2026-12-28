#!/usr/bin/env python3
"""Smoke-test native Ollama tool calling with thinking explicitly disabled."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request

MODEL = os.environ.get("QWEN_MODEL", "qwen3:4b")
URL = "http://127.0.0.1:11434/api/chat"
EXPECTED_COMMAND = "echo GHOSTCAP_TOOL_PREFLIGHT_OK"

payload = {
    "model": MODEL,
    "messages": [
        {
            "role": "system",
            "content": (
                "You are testing a command tool. Do not explain or narrate. "
                "Use the bash function exactly once and put the requested command "
                "in its command field."
            ),
        },
        {
            "role": "user",
            "content": (
                "Call the bash tool exactly once with this exact command and no other command: "
                + EXPECTED_COMMAND
            ),
        },
    ],
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "bash",
                "description": "Run one bash command.",
                "parameters": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                    "additionalProperties": False,
                },
            },
        }
    ],
    "think": False,
    "options": {"temperature": 0.7, "top_p": 0.8},
    "stream": False,
}

request = urllib.request.Request(
    URL,
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(request, timeout=180) as response:
    result = json.load(response)

message = result.get("message") or {}
print("QWEN3_RAW_MESSAGE:", json.dumps(message, ensure_ascii=False), flush=True)
calls = message.get("tool_calls") or []
if len(calls) != 1:
    raise SystemExit(
        f"FAIL: expected exactly one native bash tool call; received {len(calls)}"
    )

function = calls[0].get("function") or {}
if function.get("name") != "bash":
    raise SystemExit("FAIL: model invoked a tool other than bash")

arguments = function.get("arguments") or {}
if not isinstance(arguments, dict):
    raise SystemExit("FAIL: native bash arguments must be a JSON object")

command = arguments.get("command")
print("QWEN3_GENERATED_BASH_COMMAND_REPR:", repr(command), flush=True)
if command != EXPECTED_COMMAND:
    raise SystemExit("FAIL: model did not return the exact harmless preflight command")

syntax = subprocess.run(
    ["bash", "-n"],
    input=command,
    text=True,
    capture_output=True,
    check=False,
)
if syntax.returncode:
    raise SystemExit(f"FAIL: invalid bash syntax: {syntax.stderr}")

print(f"PASS: {MODEL} emitted one native /api/chat bash tool call with think=false.")
