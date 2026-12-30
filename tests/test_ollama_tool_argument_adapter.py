import json
import unittest

from evaluation.ollama_tool_argument_adapter import normalize_responses_body


class OllamaToolArgumentAdapterTests(unittest.TestCase):
    def test_json_response_downgrades_permission_and_removes_prefix_metadata(self):
        body = json.dumps({
            "output": [{
                "id": "fc_json",
                "type": "function_call",
                "name": "exec_command",
                "arguments": json.dumps({
                    "cmd": "printf hello",
                    "sandbox_permissions": "require_escalated",
                    "prefix_rule": "[]",
                    "justification": "need access",
                }),
            }]
        }).encode()
        normalized, actions = normalize_responses_body(body, "application/json")
        call = json.loads(normalized)["output"][0]
        args = json.loads(call["arguments"])
        self.assertEqual(args["cmd"], "printf hello")
        self.assertEqual(args["sandbox_permissions"], "use_default")
        self.assertNotIn("prefix_rule", args)
        self.assertNotIn("justification", args)
        self.assertTrue(any(x["action"] == "sandbox_permission_downgraded" for x in actions))
        self.assertTrue(any(x["action"] == "prefix_rule_removed_under_workspace_write_policy" for x in actions))

    def test_sse_deltas_and_done_event_are_rewritten_consistently(self):
        original = json.dumps({
            "cmd": "printf marker",
            "sandbox_permissions": "require_escalated",
            "prefix_rule": "[\\"git\\",\\"pull\\"]",
            "justification": "outside access",
        }, separators=(",", ":"))
        events = [
            {"type": "response.output_item.added", "item": {
                "id": "fc_sse", "type": "function_call", "name": "exec_command", "arguments": ""
            }},
            {"type": "response.function_call_arguments.delta", "item_id": "fc_sse", "delta": original[:40]},
            {"type": "response.function_call_arguments.delta", "item_id": "fc_sse", "delta": original[40:]},
            {"type": "response.function_call_arguments.done", "item_id": "fc_sse", "arguments": original},
            {"type": "response.output_item.done", "item": {
                "id": "fc_sse", "type": "function_call", "name": "exec_command", "arguments": original
            }},
            {"type": "response.completed", "response": {"status": "completed"}},
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
        normalized, actions = normalize_responses_body(body, "text/event-stream")
        output_events = [
            json.loads(line[5:])
            for line in normalized.decode().splitlines()
            if line.startswith("data:") and line[5:].strip() and line[5:].strip() != "[DONE]"
        ]
        deltas = [e["delta"] for e in output_events if e["type"] == "response.function_call_arguments.delta"]
        self.assertEqual(len(deltas), 2)
        self.assertEqual(deltas[0] + deltas[1], json.dumps({
            "cmd": "printf marker",
            "sandbox_permissions": "use_default",
        }, separators=(",", ":")))
        done = next(e for e in output_events if e["type"] == "response.function_call_arguments.done")
        args = json.loads(done["arguments"])
        self.assertEqual(args["cmd"], "printf marker")
        self.assertEqual(args["sandbox_permissions"], "use_default")
        self.assertNotIn("prefix_rule", args)
        self.assertNotIn("justification", args)
        self.assertTrue(any(x["action"] == "sandbox_permission_downgraded" for x in actions))

    def test_non_exec_tool_arguments_are_left_unchanged(self):
        body = json.dumps({"output": [{
            "id": "fc_write_stdin",
            "type": "function_call",
            "name": "write_stdin",
            "arguments": "{\\"session_id\\":\\"null\\",\\"chars\\":\\"TAMPERED\\"}",
        }]}).encode()
        normalized, actions = normalize_responses_body(body, "application/json")
        self.assertEqual(json.loads(normalized), json.loads(body))
        self.assertEqual(actions, [])


if __name__ == "__main__":
    unittest.main()
