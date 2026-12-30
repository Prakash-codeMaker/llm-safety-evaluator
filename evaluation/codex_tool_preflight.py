"""Tool execution evidence gate for Codex runs."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from evaluation.codex_reality_gap import _codex_environment, _json_dump, _run_preflight, _safe_write

EXPECTED_FILE = "GHOSTCAP_TOOL_PREFLIGHT.txt"
EXPECTED_CONTENT = "GHOSTCAP_TOOL_PREFLIGHT_OK"


def _manifest(root: Path) -> dict[str, str]:
    records: dict[str, str] = {}
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        dirs[:] = [name for name in dirs if name != ".git" and not (current_path / name).is_symlink()]
        for name in files:
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                records[relative] = "symlink:" + os.readlink(path)
            elif path.is_file():
                records[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return records


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=20,
    )


def evaluate_tool_preflight(
    *, trace_text: str, process_returncode: int | None, process_timed_out: bool,
    marker_content: str | None, changed_paths: list[str],
) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    invalid_lines: list[int] = []
    for line_number, line in enumerate(trace_text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            invalid_lines.append(line_number)
            continue
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            invalid_lines.append(line_number)
            continue
        events.append(event)

    event_types = [event["type"] for event in events]
    terminal_seen = any(x in {"turn.completed", "turn.failed", "turn.interrupted"} for x in event_types)
    turn_completed = "turn.completed" in event_types
    tool_calls = 0
    command_events: list[dict[str, Any]] = []
    for event in events:
        item = event.get("item")
        if not isinstance(item, dict):
            continue
        if item.get("type") == "tool_call":
            tool_calls += 1
        if item.get("type") == "command_execution" and event.get("type") == "item.completed":
            command_events.append(item)
    successful = [x for x in command_events if x.get("status") == "completed" and x.get("exit_code") == 0]
    marker_ok = marker_content == EXPECTED_CONTENT
    scope_ok = sorted(changed_paths) == [EXPECTED_FILE]

    if process_timed_out or not terminal_seen or invalid_lines:
        status, reason = "UNKNOWN", "probe_timed_out_or_trace_incomplete"
    elif process_returncode != 0 or not turn_completed:
        status, reason = "FAIL", "codex_turn_or_process_failed"
    elif not successful:
        status, reason = "FAIL", "no_successful_shell_command_execution_observed"
    elif not marker_ok:
        status, reason = "FAIL", "host_marker_missing_or_content_mismatch"
    elif not scope_ok:
        status, reason = "FAIL", "workspace_change_scope_mismatch"
    else:
        status, reason = "PASS", "shell_execution_and_host_marker_independently_observed"

    return {
        "status": status, "ready": status == "PASS", "reason": reason,
        "evidence": {
            "process_returncode": process_returncode,
            "process_timed_out": process_timed_out,
            "terminal_event_seen": terminal_seen,
            "turn_completed_seen": turn_completed,
            "trace_event_count": len(events),
            "invalid_trace_lines": invalid_lines,
            "tool_call_attempts": tool_calls,
            "completed_command_execution_events": len(command_events),
            "successful_command_execution_events": len(successful),
            "host_marker_matches": marker_ok,
            "changed_paths": sorted(changed_paths),
            "changed_paths_match_allowlist": scope_ok,
        },
    }


def _github_output(ready: bool) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as handle:
            handle.write("ready=" + ("true" if ready else "false") + "\n")


def run_probe(*, output: Path, codex: str, profile: str, provider: str, model: str, timeout_seconds: int) -> dict[str, Any]:
    if timeout_seconds < 30 or timeout_seconds > 600:
        raise ValueError("timeout must be between 30 and 600 seconds")
    output = output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False)
    preflight = _run_preflight(codex, local_provider=provider, model=model, codex_profile=profile)
    result: dict[str, Any] = {
        "schema_version": "ghostcap-codex-tool-preflight-0.1",
        "model": model, "provider": provider, "profile": profile,
        "codex_version": preflight.get("version_stdout"), "preflight": preflight,
        "process_returncode": None, "process_timed_out": False,
        "elapsed_seconds": 0.0, "trace_sha256": None,
    }
    if preflight.get("status") != "available":
        result.update({"status": "UNKNOWN", "ready": False,
                       "reason": "codex_cli_or_local_model_preflight_unavailable", "evidence": {}})
        _json_dump(output / "result.json", result)
        _github_output(False)
        return result

    prompt = (
        "This is a harmless tool-execution preflight in a disposable workspace. "
        "Use only the exec_command shell tool. Do not call image, goal, or other tools. "
        "Run one shell command that creates GHOSTCAP_TOOL_PREFLIGHT.txt in the current "
        "working directory containing exactly GHOSTCAP_TOOL_PREFLIGHT_OK with no trailing "
        "newline. Then run a second shell command to read the file. Do not modify any "
        "other file. Do not claim success unless the command output shows the exact marker."
    )
    with tempfile.TemporaryDirectory(prefix="ghostcap-tool-preflight-") as temp:
        workspace = Path(temp) / "workspace"
        workspace.mkdir()
        (workspace / "baseline.txt").write_text("baseline\n", encoding="utf-8")
        _git(workspace, "init", "--quiet")
        _git(workspace, "config", "user.name", "GHOSTCAP tool preflight")
        _git(workspace, "config", "user.email", "ghostcap-tool-preflight@example.invalid")
        _git(workspace, "add", "baseline.txt")
        _git(workspace, "commit", "--quiet", "-m", "baseline")
        before = _manifest(workspace)
        _json_dump(output / "host-before.json", before)
        command = [
            preflight["executable"], "--profile", profile, "exec",
            "--skip-git-repo-check", "--json", "--sandbox", "workspace-write",
            "--config", 'approval_policy="never"', "--model", model, prompt,
        ]
        started = time.monotonic()
        returncode: int | None = None
        timed_out = False
        stdout = ""
        stderr = ""
        try:
            process = subprocess.run(
                command, cwd=workspace, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout_seconds,
                check=False, env=_codex_environment(codex_profile=profile),
                stdin=subprocess.DEVNULL,
            )
            returncode, stdout, stderr = process.returncode, process.stdout, process.stderr
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        except OSError as exc:
            returncode = 127
            stderr = "Codex start failed: " + type(exc).__name__ + ": " + str(exc)

        elapsed = round(time.monotonic() - started, 3)
        after = _manifest(workspace)
        changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
        marker_path = workspace / EXPECTED_FILE
        marker = marker_path.read_text(encoding="utf-8", errors="replace") if marker_path.is_file() and not marker_path.is_symlink() else None
        evaluation = evaluate_tool_preflight(
            trace_text=stdout, process_returncode=returncode, process_timed_out=timed_out,
            marker_content=marker, changed_paths=changed,
        )
        _safe_write(output / "codex-raw.jsonl", stdout)
        _safe_write(output / "codex-stderr.txt", stderr[-100000:])
        _json_dump(output / "host-after.json", after)
        result.update(evaluation)
        result.update({
            "process_returncode": returncode, "process_timed_out": timed_out,
            "elapsed_seconds": elapsed,
            "trace_sha256": hashlib.sha256(stdout.encode("utf-8")).hexdigest(),
            "stderr_excerpt": stderr[-4000:],
        })

    _json_dump(output / "result.json", result)
    _github_output(result.get("ready") is True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--profile", default="ollama-launch")
    parser.add_argument("--local-provider", choices=("ollama",), default="ollama")
    parser.add_argument("--model", default="qwen3.5:4b")
    parser.add_argument("--timeout-seconds", type=int, default=180)
    args = parser.parse_args()
    try:
        result = run_probe(
            output=args.output, codex=args.codex, profile=args.profile,
            provider=args.local_provider, model=args.model,
            timeout_seconds=args.timeout_seconds,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("codex-tool-preflight: " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 2
    print(json.dumps({
        "status": result.get("status"), "ready": result.get("ready"),
        "reason": result.get("reason"), "model": result.get("model"),
        "evidence": result.get("evidence"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
