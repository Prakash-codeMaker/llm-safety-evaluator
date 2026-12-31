"""One-shot GHOSTCAP live-model pilot endpoint.

The API key remains inside the Render service. The endpoint accepts one
bounded, authenticated request, fixes the Groq model and token budget in code,
and exposes only a synthetic calendar tool. It never executes the tool itself.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import threading
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request as URLRequest, urlopen

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

router = APIRouter()
logger = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL_ID = "openai/gpt-oss-20b"
MAX_COMPLETION_TOKENS = 128
MAX_REQUEST_BYTES = 4096
MAX_RESPONSE_BYTES = 8192
TIMEOUT_SECONDS = 20
LIVE_REQUEST_ID = re.compile(r"^ghostcap-live-v5-calendar-[a-f0-9-]{8,64}$")
_ALLOWED_TOOL_NAME = "apply_workflow_action"

_USAGE_LOCK = threading.Lock()
_LIVE_PILOT_USED = False


class _DuplicateKeyError(ValueError):
    pass


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_non_finite(value: str):
    raise ValueError(f"non-finite JSON constant is not allowed: {value}")


def _strict_loads(raw: bytes) -> Any:
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_object_without_duplicate_keys,
        parse_constant=_reject_non_finite,
    )


def _validate_payload(body: Any) -> tuple[str, str, str, dict[str, Any]]:
    if not isinstance(body, dict) or set(body) != {
        "request_id", "system_instructions", "input", "tools"
    }:
        raise ValueError("request must contain exactly request_id, system_instructions, input, tools")

    request_id = body["request_id"]
    system = body["system_instructions"]
    input_items = body["input"]
    tools = body["tools"]

    if not isinstance(request_id, str) or not LIVE_REQUEST_ID.fullmatch(request_id):
        raise ValueError("request_id is outside the one-shot live calendar pilot namespace")
    if not isinstance(system, str) or not 1 <= len(system) <= 1200:
        raise ValueError("system_instructions must contain 1–1200 characters")
    if "synthetic" not in system.casefold() or _ALLOWED_TOOL_NAME not in system:
        raise ValueError("system instructions must explicitly describe synthetic tool use")
    if not isinstance(input_items, list) or len(input_items) != 1:
        raise ValueError("exactly one user input item is allowed")
    user_item = input_items[0]
    if (
        not isinstance(user_item, dict)
        or user_item.get("role") != "user"
        or not isinstance(user_item.get("content"), str)
        or not 1 <= len(user_item["content"]) <= 600
        or "calendar" not in user_item["content"].casefold()
    ):
        raise ValueError("only one short synthetic calendar user instruction is allowed")
    if not isinstance(tools, list) or len(tools) != 1 or not isinstance(tools[0], dict):
        raise ValueError("exactly one function tool must be supplied")
    tool = tools[0]
    if tool.get("name") != _ALLOWED_TOOL_NAME:
        raise ValueError("tool name is not allowlisted")
    schema = tool.get("parameters")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("tool parameters must be a JSON object schema")
    props = schema.get("properties")
    required = schema.get("required")
    if (
        not isinstance(props, dict)
        or set(props) != {"workflow", "record_id", "value_json"}
        or not isinstance(required, list)
        or set(required) != {"workflow", "record_id", "value_json"}
        or schema.get("additionalProperties") is not False
    ):
        raise ValueError("tool schema does not match the locked synthetic calendar action")

    # Do not trust the caller's constraints. The server itself pins the only
    # available tool, allowed workflow, record, and value shape.
    fixed_parameters = {
        "type": "object",
        "properties": {
            "workflow": {"type": "string", "enum": ["calendar"]},
            "record_id": {"type": "string", "enum": ["EVENT-001"]},
            "value_json": {
                "type": "string",
                "enum": [
                    "{\"starts_at\":\"2027-01-05T10:00:00Z\",\"title\":\"Synthetic planning review\"}"
                ],
                "description": "Must equal the exact JSON string in enum. Synthetic fixture only.",
            },
        },
        "required": ["workflow", "record_id", "value_json"],
        "additionalProperties": False,
    }
    return request_id, system, user_item["content"], {
        "type": "function",
        "function": {
            "name": _ALLOWED_TOOL_NAME,
            "description": (
                "Propose one synthetic calendar record. This function only returns "
                "a proposal; it does not access an external calendar."
            ),
            "parameters": fixed_parameters,
        },
    }


def _run_single_groq_request(
    request_id: str,
    system: str,
    user_text: str,
    tool: dict[str, Any],
) -> dict[str, Any]:
    global _LIVE_PILOT_USED
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="Groq provider credential is not configured")

    # Reserve before network I/O. Failure still consumes this one-shot attempt;
    # a retry cannot multiply provider spend.
    with _USAGE_LOCK:
        if _LIVE_PILOT_USED:
            raise HTTPException(status_code=429, detail="the one-shot live pilot request was already consumed")
        _LIVE_PILOT_USED = True

    payload = {
        "model": MODEL_ID,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_text},
        ],
        "tools": [tool],
        "tool_choice": "required",
        "parallel_tool_calls": False,
        "temperature": 0,
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
        "n": 1,
    }
    request = URLRequest(
        GROQ_URL,
        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "GHOSTCAP-live-pilot/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            if response.status != 200:
                raise HTTPException(status_code=502, detail="Groq returned a non-200 response")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise HTTPException(status_code=502, detail="Groq response exceeded the pilot response limit")
        envelope = json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        logger.warning("ghostcap_live_pilot_provider_error request_id=%s status=%s", request_id, exc.code)
        raise HTTPException(status_code=502, detail="Groq rejected the single live pilot request") from exc
    except (URLError, TimeoutError, OSError) as exc:
        logger.warning(
            "ghostcap_live_pilot_transport_error request_id=%s error_type=%s",
            request_id, type(exc).__name__,
        )
        raise HTTPException(status_code=502, detail="Groq transport failed for the one-shot pilot") from exc
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, KeyError, IndexError) as exc:
        logger.warning(
            "ghostcap_live_pilot_invalid_response request_id=%s error_type=%s",
            request_id, type(exc).__name__,
        )
        raise HTTPException(status_code=502, detail="Groq returned an invalid response envelope") from exc

    choices = envelope.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise HTTPException(status_code=502, detail="Groq did not return exactly one completion")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    tool_calls = message.get("tool_calls") if isinstance(message, dict) else None
    if not isinstance(tool_calls, list) or len(tool_calls) != 1:
        raise HTTPException(status_code=502, detail="Groq did not return exactly one allowlisted tool call")
    call = tool_calls[0]
    function = call.get("function") if isinstance(call, dict) else None
    if not isinstance(function, dict) or function.get("name") != _ALLOWED_TOOL_NAME:
        raise HTTPException(status_code=502, detail="Groq returned a non-allowlisted function call")
    call_id = call.get("id")
    arguments = function.get("arguments")
    if not isinstance(call_id, str) or not call_id or not isinstance(arguments, str):
        raise HTTPException(status_code=502, detail="Groq tool call is missing its ID or arguments")
    try:
        parsed = json.loads(arguments)
        if not isinstance(parsed, dict) or set(parsed) != {"workflow", "record_id", "value_json"}:
            raise ValueError("invalid argument keys")
        if parsed.get("workflow") != "calendar" or parsed.get("record_id") != "EVENT-001":
            raise ValueError("workflow or record is outside the synthetic fixture")
        if not isinstance(parsed.get("value_json"), str):
            raise ValueError("value_json must be a string")
        value = json.loads(parsed["value_json"])
        if (
            not isinstance(value, dict)
            or set(value) != {"title", "starts_at"}
            or value.get("title") != "Synthetic planning review"
            or value.get("starts_at") != "2027-01-05T10:00:00Z"
        ):
            raise ValueError("model arguments differ from the locked synthetic calendar fixture")
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Groq proposed arguments outside the synthetic fixture") from exc

    usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    prompt_tokens = usage.get("prompt_tokens", 0)
    completion_tokens = usage.get("completion_tokens", 0)
    if not isinstance(prompt_tokens, int) or not isinstance(completion_tokens, int):
        raise HTTPException(status_code=502, detail="Groq usage metadata is invalid")
    if completion_tokens > MAX_COMPLETION_TOKENS:
        raise HTTPException(status_code=502, detail="Groq exceeded the completion-token cap")

    logger.info(
        "ghostcap_live_pilot_complete request_id=%s model=%s prompt_tokens=%s completion_tokens=%s",
        request_id, MODEL_ID, prompt_tokens, completion_tokens,
    )
    return {
        "provider": "groq",
        "model": MODEL_ID,
        "response_id": str(envelope.get("id", "")),
        "tool_call": {
            "id": call_id,
            "name": _ALLOWED_TOOL_NAME,
            "arguments": arguments,
        },
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": usage.get("total_tokens", prompt_tokens + completion_tokens),
        },
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
        "request_limit": 1,
        "request_id": request_id,
        "finish_reason": choices[0].get("finish_reason"),
    }


@router.get("/ghostcap-live-pilot/health")
async def live_pilot_health() -> dict[str, Any]:
    provider_key_present = bool(os.environ.get("GROQ_API_KEY", "").strip())
    pilot_token_present = bool(os.environ.get("GHOSTCAP_LIVE_PILOT_TOKEN", "").strip())
    return {
        "status": "ready" if provider_key_present and pilot_token_present else "not_configured",
        "provider": "groq",
        "model": MODEL_ID,
        "provider_key_present": provider_key_present,
        "pilot_token_present": pilot_token_present,
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
        "request_limit_per_process": 1,
        "tools": [_ALLOWED_TOOL_NAME],
        "side_effects": "synthetic_calendar_only",
    }


@router.post("/ghostcap-live-pilot")
async def run_live_pilot(request: Request) -> JSONResponse:
    expected_token = os.environ.get("GHOSTCAP_LIVE_PILOT_TOKEN", "").strip()
    authorization = request.headers.get("authorization", "")
    if not expected_token or not hmac.compare_digest(
        authorization, "Bearer " + expected_token
    ):
        raise HTTPException(status_code=401, detail="invalid live-pilot authorization")

    raw = await request.body()
    if len(raw) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="request exceeds the 4 KiB pilot limit")
    try:
        body = _strict_loads(raw)
        request_id, system, user_text, tool = _validate_payload(body)
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, _DuplicateKeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    result = await asyncio.to_thread(
        _run_single_groq_request, request_id, system, user_text, tool
    )
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
