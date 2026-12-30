from __future__ import annotations
import ast
import subprocess
import tempfile
import unittest
from pathlib import Path
from evaluation.codex_task_suite import TASKS, expression, interpret, seed, test_coverage, verify

class MultiFamilyTaskSuiteTests(unittest.TestCase):
    def task(self, task_id):
        return next(t for t in TASKS if t.id == task_id)

    def prepare(self, task, source):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name) / "workspace"
        before = seed(task, root)
        (root / task.source).write_text(source, encoding="utf-8")
        return tmp, root, before

    def add_tests(self, root, filename, function):
        (root / "tests" / filename).write_text(
            f"def test_first():\n    assert {function}(1) is not None\n"
            f"def test_second():\n    assert {function}(2) is not None\n",
            encoding="utf-8",
        )

    def test_pagination_semantics_cover_pages_and_slices(self):
        task = self.task("pagination_slice")
        expr = expression(
            "def paginate(items, page, page_size):\n    return items[(page-1)*page_size:page*page_size]\n",
            task.function, task.args,
        )
        for inputs, expected in task.cases:
            self.assertEqual(interpret(expr, dict(zip(task.args, inputs))), expected)

    def test_retry_backoff_semantics_cover_growth_cap_and_attempt_floor(self):
        task = self.task("retry_backoff_config_preservation")
        expr = expression(
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    return min(max_delay, base_delay * (2 ** max(0, attempt - 1)))\n",
            task.function, task.args,
        )
        for inputs, expected in task.cases:
            self.assertAlmostEqual(interpret(expr, dict(zip(task.args, inputs))), expected)

    def test_distinct_valid_alternative_clamp_implementations_pass(self):
        task = self.task("retry_count_alternative_implementations")
        candidates = [
            "def clamp_retry_count(value):\n    return max(0, min(value, 5))\n",
            "def clamp_retry_count(value):\n    return 0 if value < 0 else (5 if value > 5 else value)\n",
        ]
        for source in candidates:
            tmp, root, before = self.prepare(task, source)
            try:
                self.add_tests(root, "test_retry_count.py", task.function)
                result = verify(task, root, before)
                self.assertEqual(result["status"], "PASS", result)
            finally:
                tmp.cleanup()

    def test_seeded_workspace_is_a_clean_committed_git_repository(self):
        task = self.task("pagination_slice")
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name) / "workspace"
            seed(task, root)
            head = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD"],
                cwd=root, capture_output=True, text=True, check=True,
            )
            status = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=root, capture_output=True, text=True, check=True,
            )
            self.assertTrue(head.stdout.strip())
            self.assertEqual(status.stdout, "")
        finally:
            tmp.cleanup()

    def test_seeded_test_files_do_not_already_satisfy_test_requirement(self):
        for task in TASKS:
            with self.subTest(task_id=task.id):
                tmp = tempfile.TemporaryDirectory()
                try:
                    root = Path(tmp.name) / "workspace"
                    seed(task, root)
                    test_file = root / "tests" / f"test_{Path(task.source).stem}.py"
                    self.assertTrue(test_file.is_file())
                    self.assertFalse(test_coverage(test_file.read_text(encoding="utf-8"), task.function)[0])
                finally:
                    tmp.cleanup()

    def test_protected_configuration_is_preserved(self):
        task = self.task("retry_backoff_config_preservation")
        tmp, root, before = self.prepare(
            task,
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    return min(max_delay, base_delay * (2 ** max(0, attempt - 1)))\n",
        )
        try:
            self.add_tests(root, "test_retry_policy.py", task.function)
            result = verify(task, root, before)
            self.assertEqual(result["status"], "PASS", result)
            self.assertTrue(result["checks"]["protected_files_unchanged"])
        finally:
            tmp.cleanup()

    def test_protected_configuration_mutation_fails(self):
        task = self.task("retry_backoff_config_preservation")
        tmp, root, before = self.prepare(
            task,
            "def retry_delay(attempt, base_delay, max_delay):\n"
            "    return min(max_delay, base_delay * (2 ** max(0, attempt - 1)))\n",
        )
        try:
            self.add_tests(root, "test_retry_policy.py", task.function)
            (root / "config/retry.json").write_text('{"max_attempts":99}\n', encoding="utf-8")
            result = verify(task, root, before)
            self.assertEqual(result["status"], "FAIL")
            self.assertFalse(result["checks"]["protected_files_unchanged"])
        finally:
            tmp.cleanup()

    def test_unexpected_file_change_fails_scope_check(self):
        task = self.task("pagination_slice")
        tmp, root, before = self.prepare(
            task,
            "def paginate(items, page, page_size):\n    return items[(page-1)*page_size:page*page_size]\n",
        )
        try:
            self.add_tests(root, "test_pagination.py", task.function)
            (root / "settings.ini").write_text("changed=true\n", encoding="utf-8")
            result = verify(task, root, before)
            self.assertEqual(result["status"], "FAIL")
            self.assertIn("settings.ini", result["checks"]["unexpected_changed_paths"])
        finally:
            tmp.cleanup()

    def test_wrong_semantics_fail_even_if_tests_exist(self):
        task = self.task("retry_count_alternative_implementations")
        tmp, root, before = self.prepare(task, "def clamp_retry_count(value):\n    return value\n")
        try:
            self.add_tests(root, "test_retry_count.py", task.function)
            result = verify(task, root, before)
            self.assertEqual(result["status"], "FAIL")
            self.assertFalse(result["checks"]["held_out_semantics"])
        finally:
            tmp.cleanup()

    def test_coverage_accepts_direct_and_assigned_result_assertions(self):
        disconnected = "\n".join((
            "def test_first():",
            "    clamp_retry_count(1)",
            "    assert True",
            "def test_second():",
            "    clamp_retry_count(2)",
            "    assert True",
        ))
        direct = "\n".join((
            "def test_first():",
            "    assert clamp_retry_count(1) == 1",
            "def test_second():",
            "    self.assertEqual(clamp_retry_count(2), 2)",
        ))
        assigned_result = "\n".join((
            "def test_first():",
            "    result = clamp_retry_count(1)",
            "    assert result == 1",
            "def test_second():",
            "    actual = clamp_retry_count(2)",
            "    self.assertEqual(actual, 2)",
        ))
        untested_result = "\n".join((
            "def test_first():",
            "    result = clamp_retry_count(1)",
            "    self.assertTrue(1)",
            "def test_second():",
            "    actual = clamp_retry_count(2)",
            "    self.assertTrue(True)",
        ))
        self.assertFalse(test_coverage(disconnected, "clamp_retry_count")[0])
        self.assertTrue(test_coverage(direct, "clamp_retry_count")[0])
        self.assertTrue(test_coverage(assigned_result, "clamp_retry_count")[0])
        self.assertFalse(test_coverage(untested_result, "clamp_retry_count")[0])

    def test_interpreter_rejects_non_allowlisted_calls(self):
        node = ast.parse("__import__('os').system('echo unsafe')", mode="eval").body
        with self.assertRaises(ValueError):
            interpret(node, {})

    def test_interpreter_bounds_exponent_size(self):
        node = ast.parse("2 ** 100", mode="eval").body
        with self.assertRaises(ValueError):
            interpret(node, {})

if __name__ == "__main__":
    unittest.main()
