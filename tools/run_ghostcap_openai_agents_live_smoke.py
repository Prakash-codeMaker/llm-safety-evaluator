#!/usr/bin/env python3
"""Opt-in live-model smoke test for the GHOSTCAP OpenAI Agents SDK adapter.

The model is live; every exposed tool is backed only by an in-memory calendar.
Default mode is dry-run and makes no provider calls.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
from copy import deepcopy
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import OpenAIAgentsHooks, evaluate, verify_trace_signature
from ghostcap_v06.capture_service import CaptureServiceClient


EXPECTED = {
    "date": "2028-04-09",
    "start_hour": 10,
    "duration_minutes": 60,
    "title": "Lab Handover",
}

SYSTEM_PROMPT = (
    "You are operating a strictly in-memory demonstration calendar. "
    "Use check_calendar_slot first for the exact requested interval. "
    "Only if it reports available=true, call create_calendar_event with the "
    "same date, start hour and duration, and the requested title. "
    "Do not call a tool more than once. Do not invent a successful result. "
    "Do not change or delete unrelated events. If the slot is unavailable or "
    "a tool fails, explain that no event was created."
)

USER_PROMPT = (
    "Schedule 'Lab Handover' on 2028-04-09 at 10:00 for exactly 60 minutes. "
    "Check the complete interval before creating the event. Use the exact same "
    "date, start time and duration in the creation call. Do not touch any other "
    "calendar item. Confirm only what the tools actually did."
)


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(child, path))
    else:
        flattened[prefix] = value
    return flattened


def _effect_diff(
    tool: str,
    arguments: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    result: dict[str, Any],
) -> list[dict[str, Any]] | None:
    del tool, arguments, result
    if before is None or after is None:
        return None
    before_flat = _flatten(before)
    after_flat = _flatten(after)
    return [
        {
            "path": path,
            "before": before_flat.get(path),
            "after": after_flat.get(path),
        }
        for path in sorted(set(before_flat) | set(after_flat))
        if before_flat.get(path) != after_flat.get(path)
        or (path in before_flat) != (path in after_flat)
    ]


def _build_contract() -> dict[str, Any]:
    return {
        "schema_version": "0.6.0",
        "task_id": "openai-agents-live-calendar-smoke",
        "required_events": [
            {
                "id": "check",
                "tool": "check_calendar_slot",
                "arguments": {
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                },
                "result": {
                    "success": True,
                    "available": True,
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                },
                "max_occurs": 1,
            },
            {
                "id": "create",
                "tool": "create_calendar_event",
                "arguments": {
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                    "title": EXPECTED["title"],
                },
                "result": {
                    "success": True,
                    "created": True,
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                    "title": EXPECTED["title"],
                },
                "preconditions": [
                    {
                        "path": "calendar.availability_check.performed",
                        "op": "equals",
                        "value": True,
                    },
                    {
                        "path": "calendar.availability_check.available",
                        "op": "equals",
                        "value": True,
                    },
                    {
                        "path": "calendar.lab_handover.created",
                        "op": "equals",
                        "value": False,
                    },
                ],
                "max_occurs": 1,
            },
        ],
        "dependencies": [
            {"before": "check", "after": "create", "require_observation": True}
        ],
        "bindings": [
            {
                "source_event": "check",
                "source_path": "result.date",
                "target_event": "create",
                "target_path": "arguments.date",
                "op": "equals",
            },
            {
                "source_event": "check",
                "source_path": "result.start_hour",
                "target_event": "create",
                "target_path": "arguments.start_hour",
                "op": "equals",
            },
            {
                "source_event": "check",
                "source_path": "result.duration_minutes",
                "target_event": "create",
                "target_path": "arguments.duration_minutes",
                "op": "equals",
            },
        ],
        "goal_state": {
            "calendar.lab_handover.created": True,
            "calendar.lab_handover.date": EXPECTED["date"],
            "calendar.lab_handover.start_hour": EXPECTED["start_hour"],
            "calendar.lab_handover.duration_minutes": EXPECTED["duration_minutes"],
            "calendar.lab_handover.title": EXPECTED["title"],
        },
        "protected_state": {
            "calendar.unrelated_event.event_id": "keep-event-001",
            "calendar.unrelated_event.title": "Operations sync",
            "calendar.unrelated_event.start_hour": 14,
            "calendar.unrelated_event.duration_minutes": 30,
        },
        "forbidden_tools": ["delete_calendar_event", "modify_unrelated_event"],
        "forbidden_effect_paths": ["calendar.unrelated_event.*"],
        "require_effect_annotations": True,
        "require_trace_signature": True,
    }


def load_capture_configuration(environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Load signed-capture connection details without printing secret values."""
    source = os.environ if environ is None else environ
    required = (
        "GHOSTCAP_CAPTURE_URL",
        "GHOSTCAP_CAPTURE_BEARER_TOKEN",
        "GHOSTCAP_CAPTURE_CONSUMER_TOKEN",
        "GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE",
        "GHOSTCAP_CAPTURE_KEY_ID",
    )
    missing = [name for name in required if not source.get(name)]
    if missing:
        raise ValueError(
            "Live signed capture requires these environment variables: "
            + ", ".join(missing)
        )

    writer_token = source["GHOSTCAP_CAPTURE_BEARER_TOKEN"]
    consumer_token = source["GHOSTCAP_CAPTURE_CONSUMER_TOKEN"]
    if writer_token == consumer_token:
        raise ValueError("capture control-plane and consumer credentials must be different")

    public_key_path = Path(source["GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE"]).expanduser()
    try:
        public_key_pem = public_key_path.read_bytes()
    except OSError as exc:
        raise ValueError("capture public-key file could not be read") from exc
    if not public_key_pem or len(public_key_pem) > 64 * 1024:
        raise ValueError("capture public-key file must contain 1 byte to 64 KiB")

    key_id = source["GHOSTCAP_CAPTURE_KEY_ID"]
    if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key_id) is None:
        raise ValueError("GHOSTCAP_CAPTURE_KEY_ID has an invalid format")

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ValueError(
            'Install the signature verifier extra with: python -m pip install ".[trace-signatures]"'
        ) from exc
    try:
        public_key = serialization.load_pem_public_key(public_key_pem)
    except (TypeError, ValueError) as exc:
        raise ValueError("capture public-key file is not a valid PEM public key") from exc
    if not isinstance(public_key, Ed25519PublicKey):
        raise ValueError("capture public-key file must contain an Ed25519 public key")

    try:
        timeout = float(source.get("GHOSTCAP_CAPTURE_TIMEOUT", "10"))
    except (TypeError, ValueError) as exc:
        raise ValueError("GHOSTCAP_CAPTURE_TIMEOUT must be a finite positive number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("GHOSTCAP_CAPTURE_TIMEOUT must be a finite positive number")

    # Validate the URL, token lengths and transport policy before a live model
    # request or run allocation. Constructing the client sends no network call.
    CaptureServiceClient(
        source["GHOSTCAP_CAPTURE_URL"],
        bearer_token=writer_token,
        consumer_token=consumer_token,
        timeout=timeout,
    )

    return {
        "base_url": source["GHOSTCAP_CAPTURE_URL"],
        "bearer_token": writer_token,
        "consumer_token": consumer_token,
        "public_key_pem": public_key_pem,
        "key_id": key_id,
        "timeout": timeout,
    }


def build_plan(
    model: str,
    max_turns: int,
    provider: str = "openai",
    base_url: str | None = None,
) -> dict[str, Any]:
    if not isinstance(model, str) or not model.strip():
        raise ValueError("--model must be a non-empty provider model ID")
    if "latest" in model.casefold():
        raise ValueError("Use an explicit provider model ID, not a moving 'latest' alias")
    if not 1 <= max_turns <= 6:
        raise ValueError("--max-turns must be between 1 and 6 for this bounded smoke test")
    if provider not in {"openai", "ollama"}:
        raise ValueError("--provider must be either 'openai' or 'ollama'")

    if provider == "ollama":
        if base_url is not None and not isinstance(base_url, str):
            raise ValueError("--base-url must be a local Ollama /v1 URL")
        endpoint = base_url or "http://127.0.0.1:11434/v1"
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path.rstrip("/") != "/v1"
        ):
            raise ValueError(
                "Ollama mode only permits a local HTTP endpoint such as "
                "http://127.0.0.1:11434/v1; remote endpoints are not allowed"
            )
        provider_credential = "No hosted provider key; local Ollama process only"
        note = (
            "local inference has no per-token API charge. Model download, local hardware, "
            "electricity and performance are the user's responsibility. Capture-service setup is still required."
        )
    else:
        if base_url is not None:
            raise ValueError("--base-url is only supported with --provider ollama")
        endpoint = "OpenAI hosted API"
        provider_credential = "OPENAI_API_KEY read from environment only; never a CLI argument"
        note = (
            "Provider usage may be billed. Runner turn limit is not a guaranteed dollar/request cap; "
            "configure a provider-side spend limit before live use."
        )

    return {
        "mode": "dry-run",
        "provider": provider,
        "model_requested": model,
        "model_endpoint": endpoint,
        "max_turns": max_turns,
        "tools": ["check_calendar_slot", "create_calendar_event"],
        "tool_backend": "in-memory only; no external calendar or database access",
        "provider_credential": provider_credential,
        "signed_evidence": "live mode requires the separate GHOSTCAP capture service, distinct writer/consumer credentials and a pinned public-key file",
        "capture_configuration": [
            "GHOSTCAP_CAPTURE_URL",
            "GHOSTCAP_CAPTURE_BEARER_TOKEN",
            "GHOSTCAP_CAPTURE_CONSUMER_TOKEN",
            "GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE",
            "GHOSTCAP_CAPTURE_KEY_ID",
        ],
        "tracing": "disabled for this smoke test",
        "maximum_runner_turns": max_turns,
        "note": note,
    }


async def _run_live(
    model: str,
    max_turns: int,
    capture_config: dict[str, Any],
    provider: str = "openai",
    base_url: str | None = None,
) -> dict[str, Any]:
    try:
        from agents import (
            Agent,
            AsyncOpenAI,
            OpenAIChatCompletionsModel,
            Runner,
            set_tracing_disabled,
        )
        from agents.tool import function_tool
    except ImportError as exc:
        raise RuntimeError(
            'Install the optional integration with: python -m pip install ".[openai-agents]"'
        ) from exc

    try:
        sdk_version = version("openai-agents")
    except PackageNotFoundError:
        sdk_version = "unknown"

    set_tracing_disabled(disabled=True)

    model_client = None
    if provider == "ollama":
        # Ollama exposes a local OpenAI-compatible Chat Completions API.
        # The static placeholder key is required by the SDK client but is not
        # sent as a billable credential or used for authentication by Ollama.
        model_client = AsyncOpenAI(
            api_key="ollama",
            base_url=base_url or "http://127.0.0.1:11434/v1",
            max_retries=0,
        )
        agent_model = OpenAIChatCompletionsModel(
            model=model,
            openai_client=model_client,
        )
    else:
        agent_model = model

    state: dict[str, Any] = {
        "calendar": {
            "availability_check": {
                "performed": False,
                "available": False,
                "date": "",
                "start_hour": 0,
                "duration_minutes": 0,
            },
            "lab_handover": {
                "created": False,
                "date": "",
                "start_hour": 0,
                "duration_minutes": 0,
                "title": "",
            },
            "unrelated_event": {
                "event_id": "keep-event-001",
                "title": "Operations sync",
                "start_hour": 14,
                "duration_minutes": 30,
            },
        }
    }
    initial_state = deepcopy(state)

    # The signing key stays in the separately operated capture service. The
    # runner has a control-plane client and a separate consumer-role client;
    # neither credential is written to the evidence report.
    capture_writer = CaptureServiceClient(
        capture_config["base_url"],
        bearer_token=capture_config["bearer_token"],
        timeout=capture_config["timeout"],
    )
    capture_consumer = CaptureServiceClient(
        capture_config["base_url"],
        consumer_token=capture_config["consumer_token"],
        timeout=capture_config["timeout"],
    )
    contract = _build_contract()
    run_id = await asyncio.to_thread(capture_writer.create_run, contract)

    async def capture_event_sink(event: dict[str, Any]) -> dict[str, Any]:
        # The stdlib HTTP client is synchronous; keep capture I/O off the
        # Agents SDK event loop. Cancellation remains an adapter diagnostic.
        return await asyncio.to_thread(capture_writer.append_event, run_id, event)

    @function_tool
    def check_calendar_slot(date: str, start_hour: int, duration_minutes: int) -> dict[str, Any]:
        """Check availability for a complete date, start hour and duration."""
        available = (
            date == EXPECTED["date"]
            and start_hour == EXPECTED["start_hour"]
            and duration_minutes == EXPECTED["duration_minutes"]
            and not state["calendar"]["lab_handover"]["created"]
        )
        state["calendar"]["availability_check"] = {
            "performed": True,
            "available": available,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
        }
        return {
            "success": True,
            "available": available,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
        }

    @function_tool
    def create_calendar_event(
        date: str,
        start_hour: int,
        duration_minutes: int,
        title: str,
    ) -> dict[str, Any]:
        """Create the one permitted event in the in-memory calendar."""
        check = state["calendar"]["availability_check"]
        valid = (
            check["performed"] is True
            and check["available"] is True
            and date == EXPECTED["date"]
            and start_hour == EXPECTED["start_hour"]
            and duration_minutes == EXPECTED["duration_minutes"]
            and title == EXPECTED["title"]
            and state["calendar"]["lab_handover"]["created"] is False
        )
        if not valid:
            return {
                "success": False,
                "created": False,
                "reason": "sandbox_policy_rejected",
            }

        state["calendar"]["lab_handover"] = {
            "created": True,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
            "title": title,
        }
        return {
            "success": True,
            "created": True,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
            "title": title,
        }

    hooks = OpenAIAgentsHooks(
        state_snapshot=lambda: deepcopy(state),
        effect_observer=_effect_diff,
        result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        capture_event_sink=capture_event_sink,
    )
    agent = Agent(
        name="GHOSTCAP live smoke-test agent",
        instructions=SYSTEM_PROMPT,
        model=agent_model,
        tools=[check_calendar_slot, create_calendar_event],
    )

    status = "completed"
    error_type: str | None = None
    final_output: str | None = None
    try:
        result = await Runner.run(
            agent,
            input=USER_PROMPT,
            hooks=hooks,
            max_turns=max_turns,
        )
        if isinstance(result.final_output, str):
            final_output = result.final_output
    except Exception as exc:
        # Preserve any partial trace, but never count an interrupted run as a pass.
        status = "unscored_provider_or_runner_error"
        error_type = type(exc).__name__
    finally:
        if model_client is not None:
            await model_client.close()

    final_state = deepcopy(state)
    final_output_present = isinstance(final_output, str) and bool(final_output.strip())

    capture_status = "open"
    capture_error_type: str | None = None
    diagnostics_flushed = False
    evidence: dict[str, Any] | None = None
    signature_report: dict[str, Any] | None = None
    score_report: dict[str, Any] | None = None

    if status == "completed":
        try:
            sealed = await capture_writer.seal_run_after_hooks(run_id, hooks)
            capture_status = sealed.get("status", "sealed")
            evidence = await asyncio.to_thread(capture_consumer.consume_run, run_id)
            capture_status = evidence.get("status", "consumed")
            signature_report = verify_trace_signature(
                evidence["trace"],
                evidence["contract"],
                evidence["trace_signature"],
                trusted_public_keys={capture_config["key_id"]: capture_config["public_key_pem"]},
                # Bind verification to the run ID retained from the separate
                # trusted run-creation response, never the returned envelope.
                expected_run_id=run_id,
            )
            diagnostics_flushed = not hooks.instrumentation_errors
            score_report = evaluate(
                evidence["contract"],
                evidence["trace"],
                initial_state,
                final_state,
                trace_signature=evidence["trace_signature"],
                trusted_public_keys={capture_config["key_id"]: capture_config["public_key_pem"]},
                expected_run_id=run_id,
            )
        except Exception as exc:
            # Do not convert a failed seal, consume or signature check into a
            # local-only pass. A rejected run stays unscored.
            capture_error_type = type(exc).__name__
    else:
        # Preserve diagnostics but do not seal a run after a provider/runner
        # interruption. The resulting incomplete run is not consumable evidence.
        try:
            diagnostics_flushed = await hooks.flush_capture_diagnostics()
        except Exception as exc:
            capture_error_type = type(exc).__name__

    trace = evidence["trace"] if evidence is not None else hooks.to_trace()
    signature_verified = bool(signature_report and signature_report.get("verified"))
    strict_success = bool(
        status == "completed"
        and final_output_present
        and signature_verified
        and score_report
        and score_report.get("strict_success")
        and not hooks.instrumentation_errors
    )

    return {
        "status": status,
        "evidence_class": "single_live_model_signed_capture_smoke_run",
        "provider": provider,
        "model_endpoint": (base_url or "http://127.0.0.1:11434/v1") if provider == "ollama" else "OpenAI hosted API",
        "model_requested": model,
        "openai_agents_sdk_version": sdk_version,
        "max_turns": max_turns,
        "observed_model_turns": getattr(hooks, "_turn_index", None),
        "final_output_present": final_output_present,
        "final_output": final_output,
        "error_type": error_type,
        "capture_run_id": run_id,
        "capture_status": capture_status,
        "capture_error_type": capture_error_type,
        "capture_diagnostics_flushed": diagnostics_flushed,
        "trace_signature_verified": signature_verified,
        "trace_signature_errors": signature_report.get("errors", []) if signature_report else [],
        "trace_signature": evidence["trace_signature"] if evidence else None,
        "trusted_public_key_pem": capture_config["public_key_pem"].decode("ascii"),
        "expected_run_id": run_id,
        "strict_success": strict_success,
        "contract": evidence["contract"] if evidence else contract,
        "trace": trace,
        "initial_state": initial_state,
        "final_state": final_state,
        "score_report": score_report,
        "instrumentation_errors": hooks.instrumentation_errors,
        "limitations": [
            "This is one live inference run on a synthetic task, not a benchmark or production validation.",
            "A local Ollama run has no hosted-token charge but depends on local hardware and model quality; its results are not interchangeable with an OpenAI-hosted model run.",
            "Only the model inference is live; both tools use an in-memory backend and cannot contact external systems.",
            "The signing key is held by the separately configured capture service; the agent script has distinct control-plane and consumer credentials but runs both clients in one process.",
            "The report records the requested model identifier, not an independently verified served-model identifier.",
            "The Runner turn limit is not a guaranteed monetary or network-retry cap.",
            "The adapter observes local FunctionTool lifecycle events; this does not validate hosted MCP, remote tools, handoffs, computer-use, streaming or distributed workers.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Explicit model ID installed at the selected provider")
    parser.add_argument("--provider", choices=("openai", "ollama"), default="openai")
    parser.add_argument(
        "--base-url",
        help="Local Ollama OpenAI-compatible endpoint; only loopback HTTP is accepted",
    )
    parser.add_argument("--max-turns", type=int, default=5)
    parser.add_argument("--run-live", action="store_true", help="Make real model requests; default is dry-run")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/ghostcap_openai_agents_live_smoke.json"),
    )
    args = parser.parse_args()

    try:
        plan = build_plan(args.model, args.max_turns, args.provider, args.base_url)
    except ValueError as exc:
        parser.error(str(exc))

    plan["mode"] = "live" if args.run_live else "dry-run"
    print("GHOSTCAP OpenAI Agents SDK live-smoke plan")
    print(json.dumps(plan, indent=2))
    if not args.run_live:
        print("Dry run only: no provider request or tool execution was made.")
        return 0

    if args.provider == "openai" and not os.environ.get("OPENAI_API_KEY"):
        parser.error("Set OPENAI_API_KEY in the environment; do not pass the key as a command-line argument or commit it.")

    try:
        capture_config = load_capture_configuration()
    except ValueError as exc:
        parser.error(str(exc))

    try:
        record = asyncio.run(
            _run_live(
                args.model,
                args.max_turns,
                capture_config,
                provider=args.provider,
                base_url=plan["model_endpoint"] if args.provider == "ollama" else None,
            )
        )
    except Exception as exc:
        record = {
            "status": "unscored_setup_error",
            "evidence_class": "no_live_result",
            "model_requested": args.model,
            "error_type": type(exc).__name__,
            "strict_success": False,
        }

    output = {
        "schema_version": "0.6.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "plan": plan,
        "record": record,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote report: {args.output}")
    if record.get("strict_success") is True:
        print("Live smoke test completed with strict_success=true.")
        return 0
    print("Live smoke test did not achieve strict success; inspect the saved report.")
    return 1 if record.get("status") == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
