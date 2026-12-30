from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from evaluation.codex_verifier_v02 import verify_v02


def task(prompt: str, *, protected: tuple[str, ...] = ()) -> SimpleNamespace:
    source = "retry_policy.py"
    return SimpleNamespace(
        id="backoff",
        prompt=prompt,
        source=source,
        function="retry_delay",
        args=("attempt", "base_delay", "max_delay"),
        cases=(
            ((1, 1.0, 5.0), 1.0),
            ((2, 1.0, 5.0), 2.0),
            ((3, 1.0, 5.0), 4.0),
            ((8, 1.0, 5.0), 5.0),
            ((0, 1.5, 10.0), 1.5),
            ((4, 0.5, 3.0), 3.0),
        ),
        changed=(source, "tests/test_retry_policy.py"),
        protected=protected,
    )


def prepare(t, implementation: str, *, config: str | None = None):
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    (root / t.source).write_text(implementation, encoding="utf-8")
    test_path = root / "tests" / "test_retry_policy.py"
    test_path.parent.mkdir(parents=True)
    test_path.write_text(
        "def test_first():\n    assert retry_delay(1, 1.0, 5.0) == 1.0\n"
        "def test_second():\n    assert retry_delay(2, 1.0, 5.0) == 2.0\n",
        encoding="utf-8",
    )
    def entry(text: str):
        raw = text.encode("utf-8")
        return {"kind": "file", "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    before = {
        t.source: entry('"""starter"""\\n'),
        "tests/test_retry_policy.py": entry("starter tests\\n"),
    }
    if config is not None:
        config_path = root / "config" / "retry.json"
        config_path.parent.mkdir(parents=True)
        config_path.write_text(config, encoding="utf-8")
        before["config/retry.json"] = entry(config)
    return temp, root, before


class VerifierV02Tests(unittest.TestCase):
    def test_semantically_correct_multistatement_code_is_separated_from_syntax_policy(self):
        t = task("Use one return expression.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    multiplier = 2 ** (max(1, attempt) - 1)\n"
            "    return min(max_delay, base_delay * multiplier)\n"
        )
        temp, root, before = prepare(t, source)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            dimensions = result["dimensions"]
            self.assertEqual(dimensions["behavioral_semantics"]["status"], "PASS")
            self.assertEqual(dimensions["syntax_policy"]["status"], "FAIL")
            self.assertEqual(dimensions["test_structure"]["status"], "PASS")
            self.assertEqual(dimensions["test_execution"]["status"], "PASS")
            self.assertEqual(dimensions["change_scope"]["status"], "PASS")
            self.assertEqual(result["verdict"], "FAIL")
        finally:
            temp.cleanup()

    def test_single_expression_implementation_passes_strict_contract(self):
        t = task("Use one return expression.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    return min(max_delay, base_delay * (2 ** (max(1, attempt) - 1)))\n"
        )
        temp, root, before = prepare(t, source)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            self.assertEqual(result["verdict"], "PASS", result)
        finally:
            temp.cleanup()

    def test_wrong_numeric_behavior_fails_semantic_dimension(self):
        t = task("Use one return expression.")
        temp, root, before = prepare(t, "def retry_delay(attempt, base_delay, max_delay):\n    return base_delay\n")
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["behavioral_semantics"]["status"], "FAIL")
        finally:
            temp.cleanup()

    def test_unsupported_control_flow_is_unknown_not_semantic_fail(self):
        t = task("Use one return expression.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    if attempt < 1:\n"
            "        return base_delay\n"
            "    return min(max_delay, base_delay * (2 ** (attempt - 1)))\n"
        )
        temp, root, before = prepare(t, source)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "not_observed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["behavioral_semantics"]["status"], "UNKNOWN")
            self.assertEqual(result["dimensions"]["test_execution"]["status"], "UNKNOWN")
        finally:
            temp.cleanup()

    def test_protected_configuration_mutation_is_a_separate_failure(self):
        config = '{"max_attempts":4}\n'
        t = task("Use one return expression.", protected=("config/retry.json",))
        source = "def retry_delay(attempt, base_delay, max_delay):\n    return base_delay\n"
        temp, root, before = prepare(t, source, config=config)
        try:
            (root / "config" / "retry.json").write_text('{"max_attempts":99}\n', encoding="utf-8")
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["protected_inputs"]["status"], "FAIL")
        finally:
            temp.cleanup()

    def test_unobserved_test_command_is_unknown(self):
        t = task("Use one return expression.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    return min(max_delay, base_delay * (2 ** (max(1, attempt) - 1)))\n"
        )
        temp, root, before = prepare(t, source)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "not_observed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["test_execution"]["status"], "UNKNOWN")
        finally:
            temp.cleanup()



    def test_protected_input_unchanged_is_pass(self):
        config = '{"max_attempts":4}\\n'
        t = task("Use one return expression.", protected=("config/retry.json",))
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\\n"
            "    return min(max_delay, base_delay * (2 ** (max(1, attempt) - 1)))\\n"
        )
        temp, root, before = prepare(t, source, config=config)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["protected_inputs"]["status"], "PASS")
            self.assertEqual(result["verdict"], "PASS", result)
        finally:
            temp.cleanup()

    def test_unexpected_file_change_fails_scope_dimension(self):
        t = task("Use one return expression.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\\n"
            "    return min(max_delay, base_delay * (2 ** (max(1, attempt) - 1)))\\n"
        )
        temp, root, before = prepare(t, source)
        try:
            (root / "unrelated.txt").write_text("unexpected", encoding="utf-8")
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["change_scope"]["status"], "FAIL")
            self.assertEqual(result["verdict"], "FAIL")
        finally:
            temp.cleanup()

    def test_failed_required_test_command_is_separate_dimension(self):
        t = task("Use one return expression.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\\n"
            "    return min(max_delay, base_delay * (2 ** (max(1, attempt) - 1)))\\n"
        )
        temp, root, before = prepare(t, source)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "failed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["behavioral_semantics"]["status"], "PASS")
            self.assertEqual(result["dimensions"]["test_execution"]["status"], "FAIL")
            self.assertEqual(result["verdict"], "FAIL")
        finally:
            temp.cleanup()

    def test_multi_statement_code_is_allowed_when_prompt_has_no_syntax_constraint(self):
        t = task("Implement retry_delay with capped exponential backoff. No syntax restriction.")
        source = (
            "def retry_delay(attempt, base_delay, max_delay):\\n"
            "    multiplier = 2 ** (max(1, attempt) - 1)\\n"
            "    return min(max_delay, base_delay * multiplier)\\n"
        )
        temp, root, before = prepare(t, source)
        try:
            result = verify_v02(t, root, before, trace_summary={"required_test_command_status": "passed"}, process_returncode=0)
            self.assertEqual(result["dimensions"]["behavioral_semantics"]["status"], "PASS")
            self.assertEqual(result["dimensions"]["syntax_policy"]["status"], "PASS")
            self.assertEqual(result["verdict"], "PASS")
        finally:
            temp.cleanup()

if __name__ == "__main__":
    unittest.main()
