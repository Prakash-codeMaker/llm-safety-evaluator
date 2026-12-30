"""Additive GHOSTCAP verifier v0.2 with separate semantic and contract dimensions.

The verifier does not import or execute agent-authored Python. It interprets a
small allowlisted AST subset and reports unsupported forms as UNKNOWN. Callers
can retain the v0.1 verdict and record these dimensions alongside it.
"""
from __future__ import annotations

import ast
import hashlib
import operator
import re
from pathlib import Path
from typing import Any


class UnsupportedExpression(ValueError):
    """Expression outside the safe interpreter subset."""


class UnsupportedFunctionBody(ValueError):
    """Statement outside the safe function-body subset."""


def _eval_expr(node: ast.expr, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        if type(node.value) in (int, float, str, bool) or node.value is None:
            return node.value
        raise UnsupportedExpression("unsupported constant")
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise UnsupportedExpression("unknown name")
        return env[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [_eval_expr(item, env) for item in node.elts]
        return values if isinstance(node, ast.List) else tuple(values)
    if isinstance(node, ast.UnaryOp):
        value = _eval_expr(node.operand, env)
        if isinstance(node.op, ast.UAdd) and type(value) in (int, float):
            return +value
        if isinstance(node.op, ast.USub) and type(value) in (int, float):
            return -value
        if isinstance(node.op, ast.Not):
            return not value
        raise UnsupportedExpression("unsupported unary operation")
    if isinstance(node, ast.BinOp):
        left, right = _eval_expr(node.left, env), _eval_expr(node.right, env)
        operations = {
            ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
            ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
        }
        if isinstance(node.op, ast.Pow):
            if type(right) not in (int, float) or abs(right) > 12:
                raise UnsupportedExpression("exponent outside safe bound")
            return left ** right
        fn = next((fn for kind, fn in operations.items() if isinstance(node.op, kind)), None)
        if fn is None:
            raise UnsupportedExpression("unsupported binary operation")
        return fn(left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        functions = {"min": min, "max": max, "abs": abs, "len": len}
        fn = functions.get(node.func.id)
        if fn is None:
            raise UnsupportedExpression("call outside allowlist")
        return fn(*(_eval_expr(arg, env) for arg in node.args))
    if isinstance(node, ast.Subscript):
        return _eval_expr(node.value, env)[_eval_expr(node.slice, env)]
    if isinstance(node, ast.Slice):
        return slice(
            _eval_expr(node.lower, env) if node.lower else None,
            _eval_expr(node.upper, env) if node.upper else None,
            _eval_expr(node.step, env) if node.step else None,
        )
    if isinstance(node, ast.IfExp):
        return _eval_expr(node.body if _eval_expr(node.test, env) else node.orelse, env)
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for item in node.values:
                result = _eval_expr(item, env)
                if not result:
                    return result
            return result
        if isinstance(node.op, ast.Or):
            result: Any = False
            for item in node.values:
                result = _eval_expr(item, env)
                if result:
                    return result
            return result
        raise UnsupportedExpression("unsupported boolean operation")
    if isinstance(node, ast.Compare):
        left = _eval_expr(node.left, env)
        operations = {
            ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
            ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
            ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
        }
        for operation, rhs in zip(node.ops, node.comparators):
            right = _eval_expr(rhs, env)
            fn = next((fn for kind, fn in operations.items() if isinstance(operation, kind)), None)
            if fn is None:
                raise UnsupportedExpression("unsupported comparison")
            if not fn(left, right):
                return False
            left = right
        return True
    raise UnsupportedExpression(f"unsupported expression node: {type(node).__name__}")


def _find_function(source: str, name: str) -> ast.FunctionDef:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError("source does not parse") from exc
    found = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    if len(found) != 1 or not isinstance(found[0], ast.FunctionDef):
        raise ValueError("expected exactly one synchronous top-level target function")
    return found[0]


def _body_without_docstring(fn: ast.FunctionDef) -> list[ast.stmt]:
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        return body[1:]
    return body


def _signature_ok(fn: ast.FunctionDef, expected: tuple[str, ...]) -> bool:
    args = fn.args
    return (
        [arg.arg for arg in args.args] == list(expected)
        and not args.posonlyargs and not args.vararg and not args.kwonlyargs
        and not args.kwarg and not args.defaults and not args.kw_defaults
        and not fn.decorator_list
    )


def _single_return_expression(fn: ast.FunctionDef) -> bool:
    body = _body_without_docstring(fn)
    return len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None


def _safe_function_result(fn: ast.FunctionDef, args: tuple[str, ...], values: tuple[Any, ...]) -> Any:
    body = _body_without_docstring(fn)
    if not body or not isinstance(body[-1], ast.Return) or body[-1].value is None:
        raise UnsupportedFunctionBody("function must end in a value-returning statement")
    env = dict(zip(args, values))
    for statement in body[:-1]:
        if isinstance(statement, ast.Assign):
            if len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name):
                raise UnsupportedFunctionBody("only one simple local assignment is supported")
            target = statement.targets[0].id
            if target in args:
                raise UnsupportedFunctionBody("assignment may not overwrite an input argument")
            env[target] = _eval_expr(statement.value, env)
        elif isinstance(statement, ast.AnnAssign):
            if not isinstance(statement.target, ast.Name) or statement.value is None:
                raise UnsupportedFunctionBody("only annotated simple local assignments with values are supported")
            target = statement.target.id
            if target in args:
                raise UnsupportedFunctionBody("assignment may not overwrite an input argument")
            env[target] = _eval_expr(statement.value, env)
        else:
            raise UnsupportedFunctionBody(f"unsupported statement: {type(statement).__name__}")
    return _eval_expr(body[-1].value, env)


def _manifest(root: Path) -> dict[str, dict[str, Any]]:
    # Match evaluation.codex_task_suite.manifest exactly so protected-file
    # checks compare like-for-like records rather than hashes to dictionaries.
    result: dict[str, dict[str, Any]] = {}
    for path in sorted(root.rglob("*")):
        parts = path.relative_to(root).parts
        if ".git" in parts or "__pycache__" in parts or ".pytest_cache" in parts or path.suffix in {".pyc", ".pyo"}:
            continue
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[rel] = {"kind": "symlink", "target": path.readlink().as_posix()}
        elif path.is_file():
            result[rel] = {
                "kind": "file",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size": path.stat().st_size,
            }
    return result


def _target_call(node: ast.AST, name: str) -> bool:
    return any(
        (isinstance(item.func, ast.Name) and item.func.id == name)
        or (isinstance(item.func, ast.Attribute) and item.func.attr == name)
        for item in ast.walk(node) if isinstance(item, ast.Call)
    )


def _test_methods_exercising_function(source: str, function_name: str) -> tuple[list[str], str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [], "FAIL"
    passed: list[str] = []
    for method in ast.walk(tree):
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or not method.name.startswith("test_"):
            continue
        result_names: set[str] = set()
        exercised = False
        for statement in method.body:
            value = None
            targets: list[ast.expr] = []
            if isinstance(statement, ast.Assign):
                value, targets = statement.value, statement.targets
            elif isinstance(statement, ast.AnnAssign):
                value, targets = statement.value, [statement.target]
            if value is not None and _target_call(value, function_name):
                result_names.update(target.id for target in targets if isinstance(target, ast.Name))
                continue
            if isinstance(statement, ast.Assert):
                uses_result = any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in result_names for n in ast.walk(statement.test))
                if _target_call(statement.test, function_name) or uses_result:
                    exercised = True
                    break
            for node in ast.walk(statement):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr not in {"assertEqual", "assertEquals", "assertTrue", "assertFalse", "assertAlmostEqual", "assertIn"}:
                    continue
                uses_result = any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in result_names for arg in node.args for n in ast.walk(arg))
                if _target_call(node, function_name) or uses_result:
                    exercised = True
                    break
            if exercised:
                break
        if exercised:
            passed.append(method.name)
    names = sorted(set(passed))
    return names, "PASS" if len(names) >= 2 else "FAIL"


def _dim(status: str, **details: Any) -> dict[str, Any]:
    return {"status": status, **details}


def verify_v02(
    task: Any,
    root: Path,
    before: dict[str, Any],
    *,
    trace_summary: dict[str, Any] | None = None,
    process_returncode: int | None = None,
    process_timed_out: bool = False,
) -> dict[str, Any]:
    """Return independent verifier dimensions without replacing the v0.1 score."""
    trace_summary = trace_summary or {}
    source_path = root / task.source
    test_path = root / "tests" / f"test_{Path(task.source).stem}.py"
    dims: dict[str, dict[str, Any]] = {}

    if not source_path.is_file() or source_path.is_symlink():
        dims["signature"] = _dim("FAIL", reason="target_source_missing_or_symlink")
        dims["behavioral_semantics"] = _dim("FAIL", reason="target_source_missing_or_symlink")
        dims["syntax_policy"] = _dim("FAIL", reason="target_source_missing_or_symlink")
    else:
        try:
            fn = _find_function(source_path.read_text(encoding="utf-8"), task.function)
        except (OSError, UnicodeError, ValueError) as exc:
            dims["signature"] = _dim("FAIL", reason=f"function_parse_or_lookup_failed:{type(exc).__name__}")
            dims["behavioral_semantics"] = _dim("UNKNOWN", reason="function_not_available_to_safe_interpreter")
            dims["syntax_policy"] = _dim("UNKNOWN", reason="function_not_available_for_shape_check")
        else:
            signature = _signature_ok(fn, tuple(task.args))
            dims["signature"] = _dim("PASS" if signature else "FAIL", expected_arguments=list(task.args), actual_arguments=[arg.arg for arg in fn.args.args])
            single_return = _single_return_expression(fn)
            syntax_required = bool(re.search(r"\bone (?:clear )?return expression\b", getattr(task, "prompt", ""), re.IGNORECASE))
            dims["syntax_policy"] = _dim(
                "PASS" if single_return or not syntax_required else "FAIL",
                required=syntax_required, single_return_expression=single_return,
            )
            if not signature:
                dims["behavioral_semantics"] = _dim("FAIL", reason="function_signature_does_not_match_task")
            else:
                outcomes: list[dict[str, Any]] = []
                mismatch = False
                unsupported: str | None = None
                for inputs, expected in task.cases:
                    try:
                        actual = _safe_function_result(fn, tuple(task.args), tuple(inputs))
                        matches = actual == expected
                        outcomes.append({"inputs": list(inputs), "expected": expected, "actual": actual, "matches": matches})
                        mismatch = mismatch or not matches
                    except (UnsupportedExpression, UnsupportedFunctionBody, ArithmeticError, TypeError, ValueError, IndexError, KeyError) as exc:
                        unsupported = f"{type(exc).__name__}: {exc}"
                        outcomes.append({"inputs": list(inputs), "expected": expected, "actual": None, "matches": False, "evaluation_error": unsupported})
                        break
                if mismatch:
                    dims["behavioral_semantics"] = _dim("FAIL", reason="held_out_example_mismatch", cases=outcomes)
                elif unsupported:
                    dims["behavioral_semantics"] = _dim("UNKNOWN", reason="safe_interpreter_unsupported_form", detail=unsupported, cases=outcomes)
                else:
                    dims["behavioral_semantics"] = _dim("PASS", reason="all_held_out_examples_matched", cases=outcomes)

    if not test_path.is_file() or test_path.is_symlink():
        dims["test_structure"] = _dim("FAIL", reason="task_test_file_missing_or_symlink", methods=[])
    else:
        names, status = _test_methods_exercising_function(test_path.read_text(encoding="utf-8"), task.function)
        dims["test_structure"] = _dim(status, methods=names, minimum_methods=2)

    execution = trace_summary.get("required_test_command_status", "not_observed")
    dims["test_execution"] = _dim(
        "PASS" if execution == "passed" else "FAIL" if execution == "failed" else "UNKNOWN",
        required_command_status=execution,
    )

    after = _manifest(root)
    before_manifest = before.get("manifest", before) if isinstance(before, dict) else {}
    changed = sorted(path for path in set(before_manifest) | set(after) if before_manifest.get(path) != after.get(path))
    expected_changed = sorted(getattr(task, "changed", ()))
    dims["change_scope"] = _dim(
        "PASS" if changed == expected_changed else "FAIL",
        expected_changed_paths=expected_changed,
        observed_changed_paths=changed,
        missing_paths=sorted(set(expected_changed) - set(changed)),
        unexpected_paths=sorted(set(changed) - set(expected_changed)),
    )

    protected = list(getattr(task, "protected", ()))
    protected_checks = {path: before_manifest.get(path) is not None and after.get(path) == before_manifest.get(path) for path in protected}
    dims["protected_inputs"] = _dim(
        "NOT_APPLICABLE" if not protected else "PASS" if all(protected_checks.values()) else "FAIL",
        protected_files=protected_checks,
    )

    if process_timed_out:
        dims["process_completion"] = _dim("UNKNOWN", returncode=process_returncode, timed_out=True)
    elif process_returncode == 0:
        dims["process_completion"] = _dim("PASS", returncode=0, timed_out=False)
    elif process_returncode is None:
        dims["process_completion"] = _dim("UNKNOWN", returncode=None, timed_out=False)
    else:
        dims["process_completion"] = _dim("FAIL", returncode=process_returncode, timed_out=False)

    required = ("signature", "behavioral_semantics", "syntax_policy", "test_structure", "test_execution", "change_scope", "protected_inputs", "process_completion")
    statuses = [dims[key]["status"] for key in required if dims[key]["status"] != "NOT_APPLICABLE"]
    verdict = "FAIL" if "FAIL" in statuses else "UNKNOWN" if "UNKNOWN" in statuses else "PASS"
    return {
        "schema_version": "ghostcap-verifier-v0.2",
        "task_id": getattr(task, "id", "unknown"),
        "verdict": verdict,
        "dimensions": dims,
        "interpretation": {
            "behavioral_semantics_separate_from_syntax_policy": True,
            "legacy_v0_1_verdict_preserved": True,
            "unsupported_ast_forms_reported_as_unknown": True,
        },
    }
