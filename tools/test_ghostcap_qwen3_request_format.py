#!/usr/bin/env python3
"""Smoke-test native bash tool calling through the local Ollama OpenAI endpoint."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request

MODEL = os.environ.get("QWEN_MODEL", "qwen3:4b")
URL = "http://127.0.0.1:11434/v1/chat/completions"
EXPECTED_COMMAND = "echo GHOSTCAP_TOOL_PREFLIGHT_OK"

payload = {
    "model": MODEL,
    "messages": [
        {
            "role": "system",
            "content": (
                "You are testing a command tool. Do not explain or narrate. "
                "Use the bash function exactly once. "
                "Put the requested command in the function's command field. "
                "/no_think"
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
    "reasoning_effort": "none",
    "temperature": 0,
    "max_tokens": 128,
    "stream": False,
}

request = urllib.request.Request(
    URL,
    data=json.dumps(payload).encode("utf-8"),
    headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer ollama",
    },
    method="POST",
)
with urllib.request.urlopen(request, timeout=180) as response:
    result = json.load(response)

choices = result.get("choices") or []
if not choices:
    raise SystemExit("FAIL: Ollama returned no completion choices")
message = choices[0].get("message") or {}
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
if isinstance(arguments, str):
    try:
        arguments = json.loads(arguments)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"FAIL: tool arguments are not valid JSON: {exc}") from exc

if not isinstance(arguments, dict):
    raise SystemExit("FAIL: bash arguments must be a JSON object")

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

print(f"PASS: {MODEL} emitted one valid native bash tool call.")
