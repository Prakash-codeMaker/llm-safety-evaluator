#!/usr/bin/env python3
"""Smoke-test the exact LiteLLM ollama_chat path used by Mini-SWE-Agent.

This deliberately tests tool calling through LiteLLM, not a direct Ollama HTTP
request, so it catches provider mapping/serialization differences.
"""
from __future__ import annotations

import json
import os
import sys
import time

import litellm

MODEL = os.environ.get("QWEN_MODEL", "qwen3:4b")
BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
EXPECTED_COMMAND = "echo GHOSTCAP_TOOL_PREFLIGHT_OK"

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

messages = [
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
]

started = time.monotonic()
try:
    response = litellm.completion(
        model=f"ollama_chat/{MODEL}",
        api_base=BASE_URL,
        api_key=os.environ.get("OPENAI_API_KEY", "ollama"),
        messages=messages,
        tools=[tool],
        reasoning_effort="none",
        temperature=0.7,
        top_p=0.8,
        timeout=150,
    )
except Exception as exc:
    print(
        "LITELLM_PREFLIGHT_EXCEPTION:",
        type(exc).__name__,
        str(exc),
        flush=True,
    )
    raise

elapsed = time.monotonic() - started
choice = response.choices[0]
message = choice.message
calls = message.tool_calls or []
print(
    "LITELLM_PREFLIGHT_META:",
    json.dumps(
        {
            "litellm_version": getattr(litellm, "__version__", "unknown"),
            "elapsed_seconds": round(elapsed, 2),
            "finish_reason": choice.finish_reason,
            "tool_call_count": len(calls),
            "tool_calls": [call.model_dump() for call in calls],
            "content_preview": (message.content or "")[:1200],
        },
        ensure_ascii=False,
    ),
    flush=True,
)

if len(calls) != 1:
    raise SystemExit(
        f"FAIL: expected one native bash tool call through LiteLLM; received {len(calls)}"
    )

call = calls[0]
if call.function.name != "bash":
    raise SystemExit(f"FAIL: expected bash, received {call.function.name!r}")

arguments = call.function.arguments
if isinstance(arguments, str):
    arguments = json.loads(arguments)
if not isinstance(arguments, dict) or arguments.get("command") != EXPECTED_COMMAND:
    raise SystemExit(f"FAIL: incorrect bash arguments: {arguments!r}")

print(
    f"PASS: LiteLLM {getattr(litellm, '__version__', 'unknown')} "
    f"returned the exact native bash tool call in {elapsed:.2f}s.",
    flush=True,
)
