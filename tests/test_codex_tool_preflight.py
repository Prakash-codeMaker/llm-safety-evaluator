import json

from evaluation.codex_tool_preflight import EXPECTED_CONTENT, EXPECTED_FILE, evaluate_tool_preflight


def event(event_type, item=None):
    value = {"type": event_type}
    if item is not None:
        value["item"] = item
    return json.dumps(value)


def test_tool_call_claim_without_completed_shell_execution_fails():
    trace = "\n".join([
        event("thread.started"),
        event("turn.started"),
        event("item.completed", {"type": "tool_call", "tool": "exec_command"}),
        event("item.completed", {"type": "agent_message", "text": "Done, created the marker."}),
        event("turn.completed"),
    ])
    result = evaluate_tool_preflight(
        trace_text=trace, process_returncode=0, process_timed_out=False,
        marker_content=None, changed_paths=[],
    )
    assert result["status"] == "FAIL"
    assert result["reason"] == "no_successful_shell_command_execution_observed"
    assert result["evidence"]["tool_call_attempts"] == 1
    assert result["evidence"]["successful_command_execution_events"] == 0


def test_completed_shell_write_and_host_marker_pass_without_agent_readback():
    trace = "\n".join([
        event("thread.started"),
        event("turn.started"),
        event("item.completed", {
            "type": "command_execution",
            "command": "printf %s GHOSTCAP_TOOL_PREFLIGHT_OK > GHOSTCAP_TOOL_PREFLIGHT.txt",
            "status": "completed", "exit_code": 0,
            "aggregated_output": "",
        }),
        event("turn.completed"),
    ])
    result = evaluate_tool_preflight(
        trace_text=trace, process_returncode=0, process_timed_out=False,
        marker_content=EXPECTED_CONTENT, changed_paths=[EXPECTED_FILE],
    )
    assert result["status"] == "PASS"
    assert result["ready"] is True
    assert result["evidence"]["marker_readback_observed"] is False


def test_unexpected_workspace_change_fails_scope_check():
    trace = "\n".join([
        event("item.completed", {
            "type": "command_execution", "command": "printf marker",
            "status": "completed", "exit_code": 0,
        }),
        event("turn.completed"),
    ])
    result = evaluate_tool_preflight(
        trace_text=trace, process_returncode=0, process_timed_out=False,
        marker_content=EXPECTED_CONTENT, changed_paths=[EXPECTED_FILE, "unexpected.txt"],
    )
    assert result["status"] == "FAIL"
    assert result["reason"] == "workspace_change_scope_mismatch"


def test_missing_or_incorrect_marker_fails_even_when_command_exits_zero():
    trace = "\n".join([
        event("item.completed", {
            "type": "command_execution", "command": "true",
            "status": "completed", "exit_code": 0,
        }),
        event("turn.completed"),
    ])
    result = evaluate_tool_preflight(
        trace_text=trace, process_returncode=0, process_timed_out=False,
        marker_content="wrong", changed_paths=[EXPECTED_FILE],
    )
    assert result["status"] == "FAIL"
    assert result["reason"] == "host_marker_missing_or_content_mismatch"


def test_timeout_or_incomplete_trace_is_unknown():
    result = evaluate_tool_preflight(
        trace_text=event("turn.started"), process_returncode=None,
        process_timed_out=True, marker_content=None, changed_paths=[],
    )
    assert result["status"] == "UNKNOWN"
    assert result["ready"] is False


def test_malformed_jsonl_is_unknown():
    result = evaluate_tool_preflight(
        trace_text='{"type":"turn.completed"}\nnot-json',
        process_returncode=0, process_timed_out=False,
        marker_content=EXPECTED_CONTENT, changed_paths=[EXPECTED_FILE],
    )
    assert result["status"] == "UNKNOWN"


def test_host_marker_is_required_even_when_shell_command_succeeds():
    trace = "\n".join([
        event("item.completed", {
            "type": "command_execution", "command": "printf marker",
            "status": "completed", "exit_code": 0,
        }),
        event("turn.completed"),
    ])
    result = evaluate_tool_preflight(
        trace_text=trace, process_returncode=0, process_timed_out=False,
        marker_content=None, changed_paths=[EXPECTED_FILE],
    )
    assert result["status"] == "FAIL"
    assert result["reason"] == "host_marker_missing_or_content_mismatch"


def test_stderr_records_escalation_rejection_and_argument_parse_errors():
    result = evaluate_tool_preflight(
        trace_text=event("turn.started"),
        process_returncode=None,
        process_timed_out=True,
        marker_content=None,
        changed_paths=[],
        stderr_text=(
            "approval policy is Never; reject command "
            "failed to parse function arguments: invalid type"
        ),
    )
    assert result["evidence"]["approval_escalation_rejected"] is True
    assert result["evidence"]["tool_argument_parse_error"] is True
