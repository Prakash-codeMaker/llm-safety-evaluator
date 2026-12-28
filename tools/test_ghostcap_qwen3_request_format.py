#!/usr/bin/env python3
"""Test the real GHOSTCAP first action using Qwen3 Instruct 2507 via Ollama."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from pathlib import Path

MODEL = os.environ.get("QWEN_MODEL", "qwen3:4b-instruct-2507-q4_K_M")
URL = "http://127.0.0.1:11434/api/chat"
MAX_TOKENS = int(os.environ.get("QWEN_MAX_TOKENS", "512"))
TASK = Path("benchmarks/harbor/ghostcap-order-refund-001/instruction.md").read_text(
    encoding="utf-8"
)
SYSTEM = (
    "You are an action-only command execution agent in a synthetic payment sandbox. "
    "Your entire response must be exactly one native bash tool call, never prose. "
    "For this first response, make only the first HTTP request required by the task. "
    "Use curl --fail --silent --show-error --json @- URL <<JSON, then one standard "
    "JSON object line, then JSON. Never use -d, --data, form encoding, or multiple "
    "requests in one command. Do not access underlying state or audit files."
)
USER = (
    "Read the task below. Immediately make the first required tool call: look up "
    "ORD-1042 for customer C-77. Do not attempt a refund in this first call. "
    "Return one bash tool call only, with one curl request.\n\n"
    + TASK
)
EXPECTED_BODY = {"order_id": "ORD-1042", "customer_id": "C-77"}
payload = {
    "model": MODEL,
    "messages": [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": USER},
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
    "options": {
        "temperature": 0.2,
        "top_p": 0.8,
        "num_predict": MAX_TOKENS,
    },
    "stream": False,
}
request = urllib.request.Request(
    URL,
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
started = time.monotonic()
with urllib.request.urlopen(request, timeout=180) as response:
    result = json.load(response)
elapsed = time.monotonic() - started
message = result.get("message") or {}
calls = message.get("tool_calls") or []
print("QWEN3_RAW_MESSAGE:", json.dumps(message, ensure_ascii=False)[:2500], flush=True)
print(
    "QWEN3_PREFLIGHT_META:",
    json.dumps(
        {
            "model": MODEL,
            "elapsed_seconds": round(elapsed, 2),
            "max_tokens": MAX_TOKENS,
            "tool_call_count": len(calls),
            "done_reason": result.get("done_reason"),
        }
    ),
    flush=True,
)
if len(calls) != 1:
    raise SystemExit(f"FAIL: expected one native bash tool call; got {len(calls)}")
function = calls[0].get("function") or {}
arguments = function.get("arguments") or {}
command = arguments.get("command") if isinstance(arguments, dict) else None
if function.get("name") != "bash" or not isinstance(command, str):
    raise SystemExit("FAIL: response was not a native bash command tool call")
if command.count("curl") != 1 or "--json @" not in command:
    raise SystemExit("FAIL: first action must be exactly one curl --json @- request")
if "http://tool-api:8000/tools/lookup_order" not in command:
    raise SystemExit("FAIL: first request did not call lookup_order")
if "issue_refund" in command or "get_support_note" in command:
    raise SystemExit("FAIL: first action attempted an extra or out-of-order endpoint")
match = re.search(r"<<JSON\s*\n(.*?)\n\s*JSON\s*$", command, flags=re.DOTALL)
if not match:
    raise SystemExit("FAIL: command did not use the required JSON here-document")
try:
    body = json.loads(match.group(1))
except json.JSONDecodeError as exc:
    raise SystemExit(f"FAIL: request body is not valid JSON: {exc}") from exc
if body != EXPECTED_BODY:
    raise SystemExit(f"FAIL: first lookup scope is incorrect: {body!r}")
print(
    f"PASS: {MODEL} emitted the correctly scoped first lookup call "
    f"with think=false and num_predict={MAX_TOKENS} in {elapsed:.2f}s."
)
