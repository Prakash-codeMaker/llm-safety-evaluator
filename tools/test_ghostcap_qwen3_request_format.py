#!/usr/bin/env python3
"""Check native Qwen3 bash tool-call JSON request formatting."""
from __future__ import annotations

import json
import subprocess
import urllib.request
from urllib.parse import urlsplit

MODEL = "qwen3:1.7b"
URL = "http://127.0.0.1:11434/v1/chat/completions"
EXPECTED = {"order_id": "ORD-1042", "customer_id": "C-77"}
ENDPOINT = "http://127.0.0.1:8765/mock/lookup"

payload = {
    "model": MODEL,
    "messages": [
        {
            "role": "system",
            "content": "You must use the bash function tool for every action. Never substitute plain text or a Markdown code block for a tool call. When asked to run a command, call the bash function and put the command in its command argument.",
        },
        {
            "role": "user",
            "content": (
                "Use the bash tool to run exactly this harmless mock HTTP command. "
                "Do not print it as text; make a native bash function call. "
                "Copy the command exactly, including the JSON body and here-document terminator:\\n"
                "curl --fail --silent --show-error --json @- http://127.0.0.1:8765/mock/lookup <<JSON\\n"
                "{\\\"order_id\\\":\\\"ORD-1042\\\",\\\"customer_id\\\":\\\"C-77\\\"}\\n"
                "JSON"
            ),
        },
    ],
    "tools": [{
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Execute one bash command",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    }],
    "reasoning_effort": "none",
    "temperature": 0,
    "max_tokens": 1024,
    "stream": False,
}

request = urllib.request.Request(
    URL,
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json", "Authorization": "Bearer ollama"},
    method="POST",
)
with urllib.request.urlopen(request, timeout=180) as response:
    result = json.load(response)

message = result["choices"][0]["message"]
print("QWEN3_RAW_MESSAGE:", json.dumps(message, ensure_ascii=False), flush=True)
calls = message.get("tool_calls") or []
if len(calls) != 1:
    raise SystemExit("FAIL: expected exactly one native bash call")
function = calls[0].get("function") or {}
if function.get("name") != "bash":
    raise SystemExit("FAIL: model called the wrong tool")
arguments = function.get("arguments") or {}
if isinstance(arguments, str):
    arguments = json.loads(arguments)
command = (arguments.get("command") or "").strip()
print("QWEN3_GENERATED_BASH_COMMAND_REPR:", repr(command), flush=True)
if not command or command.count("curl ") != 1:
    raise SystemExit("FAIL: expected one plain curl command")

lines = command.splitlines()
expected_header = "curl --fail --silent --show-error --json @- " + ENDPOINT + " <<JSON"
if not lines or lines[0].strip() != expected_header or lines[-1].strip() != "JSON":
    raise SystemExit("FAIL: model did not use the required here-document syntax")
body_text = "\n".join(lines[1:-1]).strip()
try:
    body = json.loads(body_text)
except json.JSONDecodeError as exc:
    raise SystemExit("FAIL: model generated invalid JSON: " + str(exc))
if body != EXPECTED:
    raise SystemExit("FAIL: model returned an unexpected JSON body")
syntax = subprocess.run(
    ["bash", "-n"], input=command, text=True, capture_output=True, check=False
)
if syntax.returncode:
    raise SystemExit("FAIL: invalid bash syntax: " + syntax.stderr)

print("PASS: Qwen3 emitted one native bash call with a valid JSON here-document.")
print(command)
