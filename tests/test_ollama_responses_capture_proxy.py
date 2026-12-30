import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from evaluation.ollama_responses_capture_proxy import (
    build_capture_record,
    extract_tool_call_payloads,
)


class OllamaResponsesCaptureProxyTests(unittest.TestCase):
    def test_extracts_tool_arguments_from_sse_completed_item(self):
        arguments = json.dumps({
            "cmd": "[]",
            "max_output_tokens": "10000",
            "sandbox_permissions": "None",
        })
        events = [
            {"type": "response.output_item.done", "item": {
                "id": "fc_1", "type": "function_call", "name": "exec_command",
                "arguments": arguments,
            }},
            {"type": "response.completed", "response": {"status": "completed"}},
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
        calls = extract_tool_call_payloads(body, "text/event-stream")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "exec_command")
        self.assertEqual(calls[0]["arguments_parsed"]["max_output_tokens"], "10000")
        self.assertEqual(calls[0]["arguments_parsed"]["sandbox_permissions"], "None")

    def test_extracts_tool_arguments_from_json_response(self):
        body = json.dumps({"output": [{
            "id": "fc_2", "type": "function_call", "name": "exec_command",
            "arguments": "{\"cmd\":[\"pwd\"]}",
        }]}).encode()
        calls = extract_tool_call_payloads(body, "application/json")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["arguments_parsed"]["cmd"], ["pwd"])

    def test_preserves_schema_types_without_prompt_or_assistant_text(self):
        request = {
            "model": "llama3.2:3b",
            "input": "PRIVATE PROMPT SHOULD NOT BE STORED",
            "tools": [{
                "type": "function",
                "name": "exec_command",
                "parameters": {"type": "object", "properties": {
                    "cmd": {"type": "array", "items": {"type": "string"}},
                    "max_output_tokens": {"type": "integer"},
                }},
            }],
        }
        response = json.dumps({"output": [{
            "id": "fc_3", "type": "function_call", "name": "exec_command",
            "arguments": "{\"cmd\":\"[]\",\"max_output_tokens\":\"10000\"}",
        }]}).encode()
        record = build_capture_record(
            request_body=json.dumps(request).encode(),
            response_body=response,
            response_content_type="application/json",
            response_status=200,
            request_path="/v1/responses",
        )
        serialized = json.dumps(record)
        self.assertNotIn("PRIVATE PROMPT", serialized)
        self.assertEqual(record["model"], "llama3.2:3b")
        self.assertEqual(record["tool_schemas"][0]["parameters"]["properties"]["cmd"]["type"], "array")
        self.assertEqual(record["tool_calls"][0]["arguments_parsed"]["cmd"], "[]")


    def test_loopback_proxy_streams_and_saves_only_tool_evidence(self):
        from evaluation.ollama_responses_capture_proxy import CaptureProxyHandler

        captured_requests = []
        first_chunk_sent = threading.Event()
        allow_finish = threading.Event()
        upstream_finished = threading.Event()
        first_event = (
            "data: " + json.dumps({
                "type": "response.output_item.done",
                "item": {
                    "id": "fc_integration",
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": "{\"cmd\":[\"pwd\"]}",
                },
            }) + "\n\n"
        ).encode()
        final_event = b"data: [DONE]\n\n"

        class FakeOllamaHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                captured_requests.append(self.rfile.read(length))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(first_event)
                self.wfile.flush()
                first_chunk_sent.set()
                allow_finish.wait(timeout=3)
                try:
                    self.wfile.write(final_event)
                    self.wfile.flush()
                except OSError:
                    pass
                upstream_finished.set()

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllamaHandler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()

        previous_upstream = CaptureProxyHandler.upstream_base
        previous_capture_path = CaptureProxyHandler.capture_path
        previous_timeout = CaptureProxyHandler.timeout_seconds
        with tempfile.TemporaryDirectory() as temp:
            capture_path = Path(temp) / "captured.jsonl"
            CaptureProxyHandler.upstream_base = "http://127.0.0.1:" + str(upstream.server_port)
            CaptureProxyHandler.capture_path = capture_path
            CaptureProxyHandler.timeout_seconds = 5
            proxy = ThreadingHTTPServer(("127.0.0.1", 0), CaptureProxyHandler)
            proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            proxy_thread.start()
            allow_finish.clear()
            try:
                request_payload = {
                    "model": "llama3.2:3b",
                    "input": "THIS PROMPT MUST NOT BE SAVED",
                    "tools": [{
                        "type": "function",
                        "name": "exec_command",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "cmd": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    }],
                }
                request_bytes = json.dumps(request_payload).encode()
                request = urllib.request.Request(
                    "http://127.0.0.1:" + str(proxy.server_port) + "/v1/responses",
                    data=request_bytes,
                    headers={"Content-Type": "application/json", "Authorization": "Bearer dummy"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get("Content-Type"), "text/event-stream")
                    self.assertTrue(first_chunk_sent.wait(timeout=2))
                    first = response.read(len(first_event))
                    self.assertEqual(first, first_event)
                    # The proxy must deliver the first SSE event while upstream
                    # is still waiting to emit the remainder.
                    self.assertFalse(upstream_finished.is_set())
                    allow_finish.set()
                    rest = response.read()
                    self.assertEqual(first + rest, first_event + final_event)

                self.assertEqual(captured_requests, [request_bytes])
                self.assertTrue(capture_path.is_file())
                record = json.loads(capture_path.read_text(encoding="utf-8").splitlines()[0])
                serialized = json.dumps(record)
                self.assertNotIn("THIS PROMPT MUST NOT BE SAVED", serialized)
                self.assertNotIn("Bearer dummy", serialized)
                self.assertEqual(record["tool_schemas"][0]["name"], "exec_command")
                self.assertEqual(record["tool_calls"][0]["arguments_parsed"]["cmd"], ["pwd"])
                self.assertFalse(record["response_capture_truncated"])
            finally:
                allow_finish.set()
                proxy.shutdown()
                proxy.server_close()
                proxy_thread.join(timeout=2)
                CaptureProxyHandler.upstream_base = previous_upstream
                CaptureProxyHandler.capture_path = previous_capture_path
                CaptureProxyHandler.timeout_seconds = previous_timeout

        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


    def test_loopback_proxy_normalizes_exec_arguments_and_preserves_raw_evidence(self):
        from evaluation.ollama_responses_capture_proxy import CaptureProxyHandler

        captured_requests = []
        command = "printf %s GHOSTCAP_TOOL_PREFLIGHT_OK > GHOSTCAP_TOOL_PREFLIGHT.txt"
        raw_arguments = json.dumps({
            "cmd": command,
            "sandbox_permissions": "require_escalated",
            "prefix_rule": "[]",
            "justification": "model-generated escalation request",
            "shell": "bash",
            "workdir": "/tmp/disposable-workspace",
        }, separators=(",", ":"))
        events = [
            {"type": "response.output_item.added", "item": {
                "id": "fc_adapter", "type": "function_call",
                "name": "exec_command", "arguments": "",
            }},
            {"type": "response.function_call_arguments.delta",
             "item_id": "fc_adapter", "delta": raw_arguments[:35]},
            {"type": "response.function_call_arguments.delta",
             "item_id": "fc_adapter", "delta": raw_arguments[35:]},
            {"type": "response.function_call_arguments.done",
             "item_id": "fc_adapter", "arguments": raw_arguments},
            {"type": "response.output_item.done", "item": {
                "id": "fc_adapter", "type": "function_call",
                "name": "exec_command", "arguments": raw_arguments,
            }},
            {"type": "response.completed", "response": {"status": "completed"}},
        ]
        response_body = "".join(
            "data: " + json.dumps(event) + "\n\n" for event in events
        ).encode()

        class FakeOllamaHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                captured_requests.append(self.rfile.read(length))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                self.wfile.write(response_body)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllamaHandler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()

        previous_upstream = CaptureProxyHandler.upstream_base
        previous_capture_path = CaptureProxyHandler.capture_path
        previous_timeout = CaptureProxyHandler.timeout_seconds
        previous_adapter = CaptureProxyHandler.normalize_workspace_tools
        with tempfile.TemporaryDirectory() as temp:
            capture_path = Path(temp) / "adapter-capture.jsonl"
            CaptureProxyHandler.upstream_base = "http://127.0.0.1:" + str(upstream.server_port)
            CaptureProxyHandler.capture_path = capture_path
            CaptureProxyHandler.timeout_seconds = 5
            CaptureProxyHandler.normalize_workspace_tools = True
            proxy = ThreadingHTTPServer(("127.0.0.1", 0), CaptureProxyHandler)
            proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            proxy_thread.start()
            try:
                request_bytes = json.dumps({
                    "model": "llama3.2:3b",
                    "tools": [{
                        "type": "function",
                        "name": "exec_command",
                        "parameters": {"type": "object", "properties": {
                            "cmd": {"type": "string"},
                            "sandbox_permissions": {"type": "string", "enum": ["use_default", "require_escalated"]},
                            "prefix_rule": {"type": "array", "items": {"type": "string"}},
                        }},
                    }],
                }).encode()
                request = urllib.request.Request(
                    "http://127.0.0.1:" + str(proxy.server_port) + "/v1/responses",
                    data=request_bytes,
                    headers={"Content-Type": "application/json", "Authorization": "Bearer dummy"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    returned = response.read()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get("Content-Type"), "text/event-stream")

                self.assertEqual(captured_requests, [request_bytes])
                parsed_events = [
                    json.loads(line[5:])
                    for line in returned.decode().splitlines()
                    if line.startswith("data:") and line[5:].strip()
                ]
                done = next(e for e in parsed_events if e["type"] == "response.function_call_arguments.done")
                normalized_args = json.loads(done["arguments"])
                self.assertEqual(normalized_args["cmd"], command)
                self.assertEqual(normalized_args["sandbox_permissions"], "use_default")
                self.assertNotIn("prefix_rule", normalized_args)
                self.assertNotIn("justification", normalized_args)

                record = json.loads(capture_path.read_text(encoding="utf-8").splitlines()[0])
                self.assertTrue(record["adapter_enabled"])
                self.assertTrue(any(
                    c.get("arguments_parsed", {}).get("prefix_rule") == "[]"
                    for c in record["tool_calls"]
                    if isinstance(c.get("arguments_parsed"), dict)
                ))
                self.assertTrue(any(
                    c.get("arguments_parsed", {}).get("sandbox_permissions") == "use_default"
                    and "prefix_rule" not in c.get("arguments_parsed", {})
                    for c in record["normalized_tool_calls"]
                    if isinstance(c.get("arguments_parsed"), dict)
                ))
                actions = record["normalization_actions"]
                self.assertTrue(any(x["action"] == "sandbox_permission_downgraded" for x in actions))
                self.assertTrue(any(x["action"] == "prefix_rule_removed_under_workspace_write_policy" for x in actions))
            finally:
                proxy.shutdown()
                proxy.server_close()
                proxy_thread.join(timeout=2)
                CaptureProxyHandler.upstream_base = previous_upstream
                CaptureProxyHandler.capture_path = previous_capture_path
                CaptureProxyHandler.timeout_seconds = previous_timeout
                CaptureProxyHandler.normalize_workspace_tools = previous_adapter

        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
