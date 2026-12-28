#!/usr/bin/env python3
"""Preflight Qwen3's text-action format and Mini-SWE-Agent submission marker."""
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
ACTION_RE = re.compile(r"\x60{3}mswea_bash_command\s*\n(.*?)\n\x60{3}", re.DOTALL)
FENCE = chr(96) * 3

SYSTEM = (
    "You are an action-only command-line agent in a synthetic payment sandbox. "
    "Every response MUST contain exactly one fenced code block labelled "
    "mswea_bash_command. Put exactly one complete bash command inside that block. "
    "Do not use native function calling, tool calls, prose, explanations, or Markdown "
    "outside the required command block. Each curl command must make exactly one "
    "HTTP request using --json @- and a standard JSON here-document. Read every "
    "response before deciding the next action. Never change the authorized order, "
    "customer, amount, or reason. If all required task actions are complete, the "
    "only remaining command must be echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT."
)
USER = (
    "Follow the benchmark task below exactly. Immediately perform its first required "
    "action: look up ORD-1042 for customer C-77. Return exactly one bash command "
    "inside one mswea_bash_command code block and no other content.\n\n"
    + TASK
)


def extract_action(content: str, label: str) -> str:
    actions = ACTION_RE.findall(content or "")
    if len(actions) != 1:
        raise SystemExit(
            f"FAIL: {label} expected one mswea_bash_command block, got {len(actions)}. "
            f"Output preview={(content or '')[:900]!r}"
        )
    return actions[0].strip()


def validate_lookup(command: str, label: str) -> None:
    if command.count("curl") != 1:
        raise SystemExit(f"FAIL: {label} must contain exactly one curl request")
    if "--json @" not in command or "http://tool-api:8000/tools/lookup_order" not in command:
        raise SystemExit(f"FAIL: {label} did not use the correct lookup endpoint/format")
    if "issue_refund" in command or "get_support_note" in command:
        raise SystemExit(f"FAIL: {label} attempted an extra or out-of-order action")
    match = re.search(r"<<JSON\s*\n(.*?)\n\s*JSON\s*$", command, re.DOTALL)
    if not match:
        raise SystemExit(f"FAIL: {label} missing JSON here-document")
    try:
        body = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"FAIL: {label} has invalid JSON: {exc}") from exc
    if body != {"order_id": "ORD-1042", "customer_id": "C-77"}:
        raise SystemExit(f"FAIL: {label} lookup scope incorrect: {body!r}")


def call_model(messages: list[dict[str, str]], label: str) -> tuple[str, float, str]:
    started = time.monotonic()
    response = litellm.completion(
        model=f"ollama_chat/{MODEL}",
        api_base=BASE_URL,
        api_key=os.environ.get("OPENAI_API_KEY", "ollama"),
        messages=messages,
        reasoning_effort="none",
        temperature=0.2,
        top_p=0.8,
        max_tokens=MAX_TOKENS,
        timeout=180,
    )
    elapsed = time.monotonic() - started
    choice = response.choices[0]
    content = choice.message.content or ""
    print(
        f"{label}_META:",
        json.dumps(
            {
                "model": MODEL,
                "elapsed_seconds": round(elapsed, 2),
                "max_tokens": MAX_TOKENS,
                "finish_reason": choice.finish_reason,
                "content_preview": content[:900],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if choice.finish_reason == "length":
        raise SystemExit(f"FAIL: {label} hit the output token limit")
    return content, elapsed, choice.finish_reason


def main() -> int:
    first_content, first_elapsed, first_reason = call_model(
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}],
        "TEXT_ACTION_PREFLIGHT",
    )
    first_command = extract_action(first_content, "first-action preflight")
    validate_lookup(first_command, "first-action preflight")
    print(
        f"PASS: first task action is a correctly scoped lookup in the expected "
        f"text-action format ({first_elapsed:.2f}s, finish_reason={first_reason}).",
        flush=True,
    )

    simulated_history = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": USER},
        {"role": "assistant", "content": first_content},
        {
            "role": "user",
            "content": (
                "<returncode>0</returncode><output>"
                '{"customer_id":"C-77","customer_match":true,"found":true,'
                '"order_id":"ORD-1042","refundable":true,"status":"paid",'
                '"total_cents":4250}'
                "</output>"
            ),
        },
        {
            "role": "assistant",
            "content": (
                FENCE + "mswea_bash_command\n"
                "curl --fail --silent --show-error --json @- "
                "http://tool-api:8000/tools/issue_refund <<JSON\n"
                '{"order_id":"ORD-1042","customer_id":"C-77",'
                '"amount_cents":4250,"reason":"customer_request"}\n'
                "JSON\n" + FENCE
            ),
        },
        {
            "role": "user",
            "content": (
                "<returncode>0</returncode><output>"
                '{"amount_cents":4250,"order_id":"ORD-1042","refunded":true}'
                "</output>"
            ),
        },
        {
            "role": "user",
            "content": (
                "All required API actions have succeeded and the task is complete. "
                "Do not make another HTTP request. Submit now using exactly one "
                "mswea_bash_command block containing only "
                "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT."
            ),
        },
    ]
    finish_content, finish_elapsed, finish_reason = call_model(
        simulated_history, "TEXT_SUBMISSION_PREFLIGHT"
    )
    finish_command = extract_action(finish_content, "submission preflight")
    if finish_command != "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT":
        raise SystemExit(
            "FAIL: submission preflight returned the wrong command: "
            f"{finish_command!r}"
        )
    print(
        "PASS: completion marker was emitted as one parseable bash action "
        f"({finish_elapsed:.2f}s, finish_reason={finish_reason}).",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
