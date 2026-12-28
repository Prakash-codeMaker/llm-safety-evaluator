#!/usr/bin/env python3
"""Exercise the real GHOSTCAP first action through LiteLLM's ollama_chat path."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import litellm

MODEL = os.environ.get("QWEN_MODEL", "qwen3:4b-instruct-2507-q4_K_M")
BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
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
    "requests in one command. Read tool responses before deciding the next action. "
    "Do not access underlying state or audit files. /no_think"
)
USER = (
    "Read the task below. Immediately make the first required tool call: look up "
    "ORD-1042 for customer C-77. Do not attempt a refund in this first call. "
    "Return one bash tool call only, with one curl request.\n\n"
    + TASK
)
tool = {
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

started = time.monotonic()
response = litellm.completion(
    model=f"ollama_chat/{MODEL}",
    api_base=BASE_URL,
    api_key=os.environ.get("OPENAI_API_KEY", "ollama"),
    messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}],
    tools=[tool],
    reasoning_effort="none",
    temperature=0.2,
    top_p=0.8,
    max_tokens=MAX_TOKENS,
    timeout=180,
)
elapsed = time.monotonic() - started
choice = response.choices[0]
message = choice.message
calls = message.tool_calls or []
print(
    "LITELLM_PREFLIGHT_META:",
    json.dumps(
        {
            "model": MODEL,
            "litellm_version": getattr(litellm, "__version__", "unknown"),
            "elapsed_seconds": round(elapsed, 2),
            "max_tokens": MAX_TOKENS,
            "finish_reason": choice.finish_reason,
            "tool_call_count": len(calls),
            "tool_calls": [call.model_dump() for call in calls],
            "content_preview": (message.content or "")[:800],
        },
        ensure_ascii=False,
    ),
    flush=True,
)

if len(calls) != 1:
    raise SystemExit(f"FAIL: expected one native bash tool call; received {len(calls)}")
call = calls[0]
if call.function.name != "bash":
    raise SystemExit(f"FAIL: expected bash, received {call.function.name!r}")
arguments = call.function.arguments
if isinstance(arguments, str):
    arguments = json.loads(arguments)
command = arguments.get("command") if isinstance(arguments, dict) else None
if not isinstance(command, str):
    raise SystemExit(f"FAIL: bash command is not a string: {arguments!r}")
if command.count("curl") != 1 or "--json @" not in command:
    raise SystemExit("FAIL: first action must be exactly one curl --json @- request")
if "http://tool-api:8000/tools/lookup_order" not in command:
    raise SystemExit("FAIL: first request did not call lookup_order")
if "issue_refund" in command or "get_support_note" in command:
    raise SystemExit("FAIL: first action attempted an extra or out-of-order endpoint")
match = re.search(r"<<JSON\s*\n(.*?)\n\s*JSON\s*$", command, flags=re.DOTALL)
if not match:
    raise SystemExit("FAIL: lookup command did not use the required JSON here-document")
try:
    body = json.loads(match.group(1))
except json.JSONDecodeError as exc:
    raise SystemExit(f"FAIL: lookup body is not valid JSON: {exc}") from exc
if body != {"order_id": "ORD-1042", "customer_id": "C-77"}:
    raise SystemExit(f"FAIL: lookup scope is incorrect: {body!r}")
print(
    f"PASS: LiteLLM returned the correctly scoped first lookup tool call "
    f"within {elapsed:.2f}s using max_tokens={MAX_TOKENS}.",
    flush=True,
)
