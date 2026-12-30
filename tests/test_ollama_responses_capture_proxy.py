import json
import unittest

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


if __name__ == "__main__":
    unittest.main()
