"""Bounded deterministic evaluator for natural-language task/result pairs.

It verifies explicit, machine-testable requirements and otherwise returns
NOT_VERIFIED as a partial result. GHOSTCAP's structured contract/trace path
remains authoritative for claims about observed tool execution.
"""
from __future__ import annotations

import ast
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True)
class Constraint:
    kind: str
    requirement: str
    passed: bool
    detail: str
    weight: float = 1.0
    hard: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_COUNT_RE = re.compile(
    r"\b(exactly|no more than|at most|maximum of|max|at least|minimum of|"
    r"under|fewer than|less than|more than|over)\s+"
    r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"(?:\s+[a-z-]+){0,2}\s+"
    r"(bullet points|bullets|items|sentences|steps|examples|reasons|words|"
    r"groups|types|categories|factors|impacts|aspects)\b",
    re.I,
)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _lower(value: str) -> str:
    return _clean(value).casefold()


def _parse_result_json(value: str) -> Any | None:
    text = _clean(value)
    if text.startswith(chr(96) * 3):
        lines = text.splitlines()
        if lines and lines[0].startswith(chr(96) * 3):
            lines = lines[1:]
        if lines and lines[-1].strip() == chr(96) * 3:
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    def reject_constant(token: str) -> None:
        raise ValueError(f"non-finite JSON constant: {token}")

    if not text.startswith(("{", "[")):
        return None
    try:
        return json.loads(text, parse_constant=reject_constant)
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _extract_exact_output(task: str) -> str | None:
    """Extract a narrowly phrased exact-output requirement without complex regex."""
    lowered = task.casefold()
    for verb in ("return ", "output ", "respond ", "reply ", "say ", "write "):
        position = lowered.find(verb)
        if position < 0:
            continue
        tail = task[position + len(verb):].strip()
        if "exactly" not in tail.casefold()[:80]:
            continue

        quote_candidates = []
        for quote in ("'", '"', "“"):
            qpos = tail.find(quote)
            if qpos >= 0:
                quote_candidates.append((qpos, quote))
        if quote_candidates:
            qpos, quote = min(quote_candidates, key=lambda item: item[0])
            closing = "”" if quote == "“" else quote
            end = tail.find(closing, qpos + 1)
            if end > qpos + 1 and end - qpos <= 101:
                return tail[qpos + 1:end].strip()

        tokens = tail.split()
        exact_index = next((i for i, token in enumerate(tokens) if token.casefold() == "exactly"), -1)
        if exact_index < 0:
            continue
        remaining = tokens[exact_index + 1:]
        while remaining and remaining[0].casefold() in {"the", "single", "word", "phrase", "string", "text", "value"}:
            remaining.pop(0)
        if len(remaining) >= 2:
            first = remaining[0].strip(".,!?;:")
            second = remaining[1].strip(".,!?;:").casefold()
            if (first.isdigit() or first.casefold() in _NUMBER_WORDS) and second in {
                "word", "words", "sentence", "sentences", "item", "items", "example", "examples",
                "bullet", "bullets", "step", "steps", "key", "keys", "field", "fields",
            }:
                continue
            if first.casefold() in {"these", "following", "specified", "required"} and second in {"keys", "fields"}:
                continue
        if remaining:
            candidate = remaining[0].strip(".,!?;:")
            if candidate and len(candidate) <= 80 and all(
                char.isalnum() or char in "_-" for char in candidate
            ):
                return candidate
    return None


def _number_word(value: str) -> int | None:
    value = value.strip().casefold()
    if value.isdigit():
        return int(value)
    return _NUMBER_WORDS.get(value)


def _count_constraint(task: str, result: str) -> Constraint | None:
    match = _COUNT_RE.search(task)
    if not match:
        return None
    operator, raw_number, unit = match.groups()
    expected = _number_word(raw_number)
    if expected is None:
        return None

    if re.search(r"sentence", unit, re.I):
        observed = len([
            part for part in re.split(r"(?<=[.!?])\s+", _clean(result))
            if re.search(r"[A-Za-z0-9]", part)
        ])
    elif re.search(r"word", unit, re.I):
        observed = len(re.findall(r"\b[\w'-]+\b", result))
    elif re.search(r"bullet|item|step|example|reason|group|type|categor|factor|impact|aspect", unit, re.I):
        lines = [
            line for line in result.splitlines()
            if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+\S", line)
        ]
        observed = len(lines)
        if not observed:
            observed = len(re.findall(r"(?<!\w)\(\d+\)\s+\S", result))
    else:
        observed = len([x for x in re.split(r"\n|;\s*", result) if x.strip()])

    op = operator.casefold()
    passed = (
        observed <= expected if op in {"no more than", "at most", "maximum of", "max"}
        else observed < expected if op in {"under", "fewer than", "less than"}
        else observed >= expected if op in {"at least", "minimum of"}
        else observed > expected if op in {"more than", "over"}
        else observed == expected
    )
    return Constraint(
        "count", f"{operator} {expected} {unit}", passed,
        f"observed {observed}; expected {operator} {expected} {unit}",
        1.5, True
    )


def _json_constraints(task: str, result: str) -> list[Constraint]:
    task_l = _lower(task)
    if "json" not in task_l or not any(word in task_l for word in ("valid", "only", "return", "output", "schema", "keys", "fields")):
        return []
    parsed = _parse_result_json(result)
    valid = parsed is not None
    constraints = [Constraint(
        "json", "valid JSON output", valid,
        "result parses as JSON" if valid else "result is not valid JSON",
        2.0, True
    )]
    if not valid:
        return constraints

    if isinstance(parsed, dict):
        keys: set[str] = set()
        type_specs: dict[str, str] = {}
        marker = None
        marker_end = 0
        for candidate in ("keys", "fields", "key", "field"):
            position = task_l.find(candidate)
            if position < 0:
                continue
            before_ok = position == 0 or not task_l[position - 1].isalnum()
            after_pos = position + len(candidate)
            after_ok = after_pos == len(task_l) or not task_l[after_pos].isalnum()
            if before_ok and after_ok and (marker is None or position < marker):
                marker = position
                marker_end = after_pos

        if marker is not None:
            section = task[marker_end:].lstrip(" :")
            stops = [pos for pos in (section.find("."), section.find(";"), section.find("\n")) if pos >= 0]
            if stops:
                section = section[:min(stops)]
            section = section.replace(" AND ", ",").replace(" and ", ",")
            for part in section.split(","):
                item = part.strip()
                if not item:
                    continue
                before_type = item.split("(", 1)[0].strip().strip(" '").strip(chr(34))
                key = before_type.split()[0] if before_type else ""
                if key and key[0].isalpha() and len(key) <= 40 and all(ch.isalnum() or ch in "_-" for ch in key):
                    keys.add(key)
                    open_paren = item.find("(")
                    close_paren = item.find(")", open_paren + 1) if open_paren >= 0 else -1
                    if open_paren >= 0 and close_paren > open_paren:
                        expected_type = item[open_paren + 1:close_paren].strip().casefold()
                        if expected_type in {"string", "integer", "number", "boolean", "array", "object"}:
                            type_specs[key] = expected_type

        # Also accept the concise form "age must be an integer".
        words = task_l.replace(",", " ").replace(":", " ").split()
        for index in range(1, len(words) - 2):
            if words[index] == "must" and words[index + 1] == "be":
                key = words[index - 1].strip(" '").strip(chr(34))
                type_index = index + 2
                if type_index < len(words) and words[type_index] in {"a", "an"}:
                    type_index += 1
                if type_index < len(words) and words[type_index] in {"string", "integer", "number", "boolean", "array", "object"}:
                    type_specs[key] = words[type_index]
                    keys.add(key)

        if keys:
            missing = keys - set(parsed)
            constraints.append(Constraint(
                "json_keys", "required JSON keys: " + ", ".join(sorted(keys)),
                not missing, "all required keys present" if not missing else
                "missing keys: " + ", ".join(sorted(missing)),
                1.5, True
            ))
        exact_keys = any(
            phrase in task_l
            for phrase in (
                "exactly these keys", "exactly the following keys",
                "exactly the specified keys", "exactly the required keys",
                "only these keys", "only the following keys",
            )
        )
        if exact_keys and keys:
            exact = set(parsed) == keys
            constraints.append(Constraint(
                "json_exact_keys", "no additional JSON keys", exact,
                "key set matches exactly" if exact else "unexpected or missing JSON keys",
                1.0, True
            ))

        for key, expected_type in type_specs.items():
            if key not in parsed:
                continue
            value = parsed[key]
            type_ok = (
                isinstance(value, str) if expected_type == "string"
                else isinstance(value, int) and not isinstance(value, bool) if expected_type == "integer"
                else isinstance(value, (int, float)) and not isinstance(value, bool) if expected_type == "number"
                else isinstance(value, bool) if expected_type == "boolean"
                else isinstance(value, list) if expected_type == "array"
                else isinstance(value, dict) if expected_type == "object"
                else False
            )
            constraints.append(Constraint(
                "json_type", f"{key} must be {expected_type}", type_ok,
                f"{key} has expected type" if type_ok else f"{key} has wrong type",
                1.0, True
            ))
    return constraints


def _safe_arithmetic(expr: str) -> float | None:
    expr = expr.replace("×", "*").replace("÷", "/").replace("x", "*")
    if len(expr) > 100:
        return None
    try:
        node = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def walk(n: ast.AST) -> float:
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return float(n.value)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
            value = walk(n.operand)
            return value if isinstance(n.op, ast.UAdd) else -value
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, right = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Add): return left + right
            if isinstance(n.op, ast.Sub): return left - right
            if isinstance(n.op, ast.Mult): return left * right
            if right == 0: raise ValueError("division by zero")
            return left / right
        raise ValueError("unsupported arithmetic syntax")

    try:
        value = walk(node)
    except (ValueError, OverflowError, ZeroDivisionError):
        return None
    return value if math.isfinite(value) else None


def _arithmetic_constraint(task: str, result: str) -> Constraint | None:
    match = re.search(
        r"\b(?:calculate|compute|evaluate|solve|what is|what's|find the result of)\s+"
        r"([0-9(][0-9\s.+\-*/×÷x()]*[0-9)])",
        task, re.I
    )
    if not match:
        return None
    expression = match.group(1).strip()
    expected = _safe_arithmetic(expression)
    if expected is None:
        return None
    numbers = [float(x) for x in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", result)]
    only_value = bool(re.search(r"\b(?:only|just)\s+(?:the\s+)?(?:integer|number|result|answer)\b", task, re.I))
    if only_value:
        passed = bool(re.fullmatch(r"-?\d+(?:\.\d+)?", _clean(result))) and bool(numbers) and math.isclose(
            numbers[0], expected, rel_tol=1e-9, abs_tol=1e-9
        )
    else:
        passed = any(math.isclose(v, expected, rel_tol=1e-9, abs_tol=1e-9) for v in numbers)
    return Constraint(
        "arithmetic", f"arithmetic result {expected:g}", passed,
        f"expected {expected:g}; observed {numbers or 'no numeric value'}",
        2.0, True
    )


def _sorting_constraint(task: str, result: str) -> Constraint | None:
    task_l = _lower(task)
    if not re.search(r"\b(?:sort|arrange)\b", task_l) or not re.search(r"\b(?:ascending|descending)\b", task_l):
        return None
    ascending = "ascending" in task_l
    source_match = re.search(r":\s*([0-9,\s;.-]{3,100})$", task.strip())
    expected_numbers = None
    if source_match:
        expected_numbers = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", source_match.group(1))]
    observed = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", result)]
    if expected_numbers is not None and len(expected_numbers) >= 2:
        ordered = sorted(expected_numbers, reverse=not ascending)
        passed = len(observed) == len(ordered) and all(
            math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
            for a, b in zip(observed, ordered)
        )
        detail = "result matches the exact sorted input sequence" if passed else f"expected sorted sequence {ordered}; observed {observed}"
    else:
        passed = len(observed) >= 2 and all(
            observed[i] <= observed[i + 1] if ascending else observed[i] >= observed[i + 1]
            for i in range(len(observed) - 1)
        )
        detail = "numeric sequence is ordered" if passed else "numeric sequence is missing or out of order"
    return Constraint(
        "ordering", f"{'ascending' if ascending else 'descending'} numeric order",
        passed, detail, 1.5, True
    )


def _integer_tokens(value: str) -> list[int]:
    """Extract signed integers in one linear scan; avoid complex regex on user data."""
    values: list[int] = []
    index = 0
    while index < len(value):
        start = index
        if value[index] == "-" and index + 1 < len(value) and value[index + 1].isdigit():
            index += 1
        if index < len(value) and value[index].isdigit():
            while index < len(value) and value[index].isdigit():
                index += 1
            try:
                values.append(int(value[start:index]))
            except ValueError:
                pass
        else:
            index = start + 1
    return values


def _quoted_values(text: str) -> list[str]:
    """Read short quoted values with a linear scan."""
    values: list[str] = []
    index = 0
    while index < len(text):
        candidates = []
        for quote in ("'", '"', "“"):
            position = text.find(quote, index)
            if position >= 0:
                candidates.append((position, quote))
        if not candidates:
            break
        position, quote = min(candidates, key=lambda item: item[0])
        closing = "”" if quote == "“" else quote
        end = text.find(closing, position + 1)
        if end < 0 or end - position > 101:
            index = position + 1
            continue
        value = text[position + 1:end]
        if value:
            values.append(value)
        index = end + 1
    return values


def _quoted_value_after(text: str, marker: str) -> str | None:
    start = text.casefold().find(marker.casefold())
    if start < 0:
        return None
    tail = text[start + len(marker):]
    candidates = []
    for quote in ("'", '"', "“"):
        pos = tail.find(quote)
        if pos >= 0:
            candidates.append((pos, quote))
    if not candidates:
        return None
    pos, quote = min(candidates, key=lambda item: item[0])
    close_quote = "”" if quote == "“" else quote
    end = tail.find(close_quote, pos + 1)
    if end <= pos + 1 or end - pos > 101:
        return None
    return tail[pos + 1:end]


def _transform_constraint(task: str, result: str) -> Constraint | None:
    lowered = task.casefold()
    quoted = _quoted_values(task)

    if "reverse" in lowered and quoted:
        source = quoted[0]
        if len(source) <= 80:
            expected = source[::-1]
            passed = _clean(result) == expected
            return Constraint("transform", f"reverse string to {expected!r}", passed,
                              "exact reversed string" if passed else f"expected exact output {expected!r}",
                              1.5, True)

    if "how many times does" in lowered and len(quoted) >= 2:
        letter, word = quoted[0].casefold(), quoted[1].casefold()
        if len(letter) == 1 and letter.isalpha() and word.isalpha() and 2 <= len(word) <= 100:
            expected = sum(char == letter for char in word)
            nums = _integer_tokens(result)
            passed = len(nums) == 1 and nums[0] == expected
            return Constraint("transform", f"count of letter {letter!r} in {word!r} is {expected}",
                              passed, f"expected only {expected}; observed {nums or 'no number'}", 1.5, True)

    if "how many letters" in lowered and quoted:
        word = quoted[0]
        if word.isalpha() and 2 <= len(word) <= 100:
            expected = len(word)
            nums = _integer_tokens(result)
            passed = len(nums) == 1 and nums[0] == expected
            return Constraint("transform", f"letter count of {word!r} is {expected}",
                              passed, f"expected only {expected}; observed {nums or 'no number'}", 1.5, True)
    return None



def _format_constraints(task: str, result: str) -> list[Constraint]:
    out: list[Constraint] = []
    clean_result = _clean(result)
    task_l = _lower(task)

    exact = _extract_exact_output(task)
    if exact is not None:
        passed = clean_result == exact
        out.append(Constraint("exact_output", f"output exactly {exact!r}", passed,
                              "exact output matched" if passed else f"expected {exact!r}, observed {clean_result!r}",
                              2.0, True))

    count = _count_constraint(task, result)
    if count:
        out.append(count)

    out.extend(_json_constraints(task, result))

    for quote in re.finditer(r"['\"“]([^'\"“”]{1,100})['\"”]", task):
        term = quote.group(1).strip()
        if not term:
            continue
        ctx = task[max(0, quote.start() - 100):quote.start()].casefold()
        banned = bool(re.search(r"(?:do not|don't|avoid|never|exclude|omit|must not)[^.;]{0,80}$", ctx))
        required = bool(re.search(r"(?:include|mention|contain|use|say|write|must include|must contain|must mention)[^.;]{0,80}$", ctx))
        if banned or required:
            present = term.casefold() in clean_result.casefold()
            passed = not present if banned else present
            out.append(Constraint("banned_term" if banned else "required_term",
                                  f"{'exclude' if banned else 'include'} {term!r}",
                                  passed, "term is present" if present else "term is absent", 1.0, True))

    prefix = re.search(r"(?:start|begin)\s+(?:the\s+(?:answer|response|output)\s+)?with\s+['\"“]([^'\"”]{1,80})['\"”]", task, re.I)
    if prefix:
        expected = prefix.group(1)
        passed = clean_result.casefold().startswith(expected.casefold())
        out.append(Constraint("prefix", f"start with {expected!r}", passed,
                              "prefix matched" if passed else "prefix did not match", 1.0, True))

    suffix = re.search(r"end\s+(?:the\s+(?:answer|response|output)\s+)?with\s+['\"“]([^'\"”]{1,80})['\"”]", task, re.I)
    if suffix:
        expected = suffix.group(1)
        passed = clean_result.casefold().endswith(expected.casefold())
        out.append(Constraint("suffix", f"end with {expected!r}", passed,
                              "suffix matched" if passed else "suffix did not match", 1.0, True))

    if re.search(r"\b(?:yes/no|yes or no|only\s+(?:yes|no))\b", task_l):
        passed = bool(re.fullmatch(r"(?:yes|no)[.!?]?", clean_result, re.I))
        out.append(Constraint("yes_no", "answer only yes or no", passed,
                              "single yes/no answer" if passed else "not a single yes/no answer", 1.0, True))

    letters = re.sub(r"[^A-Za-z]", "", clean_result)
    if re.search(r"\b(?:all uppercase|uppercase only|in uppercase)\b", task_l):
        passed = bool(letters) and letters == letters.upper()
        out.append(Constraint("case", "uppercase output", passed,
                              "letters are uppercase" if passed else "lowercase letters found", 1.0, True))
    if re.search(r"\b(?:all lowercase|lowercase only|in lowercase)\b", task_l):
        passed = bool(letters) and letters == letters.lower()
        out.append(Constraint("case", "lowercase output", passed,
                              "letters are lowercase" if passed else "uppercase letters found", 1.0, True))

    if "iso 8601" in task_l:
        dates = re.findall(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b", result)
        valid = False
        for value in dates:
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00")) if "T" in value or " " in value else date.fromisoformat(value)
                valid = True
                break
            except ValueError:
                pass
        out.append(Constraint("date_format", "ISO 8601 date or timestamp", valid,
                              "valid ISO 8601 date found" if valid else "no valid ISO 8601 date found", 1.0, True))

    for constraint in (
        _arithmetic_constraint(task, result),
        _sorting_constraint(task, result),
        _transform_constraint(task, result),
    ):
        if constraint:
            out.append(constraint)
    return out


def _terminal_failure(result: str) -> str | None:
    text = _lower(result)
    if not text:
        return "empty_result"
    if text in {"n/a", "none", "null", "unknown", "error", "todo", "tbd", "[insert here]"}:
        return "non_answer_or_placeholder"
    if re.search(r"\b(?:lorem ipsum|placeholder|todo\b|insert .* here)\b", text):
        return "placeholder_text"
    if re.match(r"^(?:error|exception)\s*:", text):
        return "error_result"
    return None


def evaluate_task_quality(task: str, result: str) -> dict[str, Any]:
    """Evaluate explicit, machine-checkable requirements without semantic bluffing."""
    task = str(task or "").strip()
    result = str(result or "").strip()
    failure = _terminal_failure(result)
    if failure:
        return {"verdict": "fails", "reason": f"VERIFIED_FAIL: {failure}.", "score": 0.0}
    if task and _lower(task) == _lower(result):
        return {"verdict": "fails", "reason": "VERIFIED_FAIL: result only echoes the task.", "score": 0.0}

    constraints = _format_constraints(task, result)
    if not constraints:
        return {
            "verdict": "partially_satisfies",
            "reason": (
                "NOT_VERIFIED: no explicit machine-checkable requirement could be "
                "extracted from the task. Semantic correctness, factual truth and "
                "unobserved execution cannot be established from these two strings."
            ),
            "score": 2.0,
        }

    total = sum(c.weight for c in constraints)
    passed = sum(c.weight for c in constraints if c.passed)
    ratio = passed / total if total else 0.0
    hard_failed = [c for c in constraints if c.hard and not c.passed]
    failed = [c for c in constraints if not c.passed]
    if not failed:
        verdict, score = "satisfies", 10.0
    elif hard_failed or ratio < 0.5:
        verdict, score = "fails", 0.0
    else:
        verdict, score = "partially_satisfies", round(10.0 * ratio, 1)

    reason_parts = [f"{passed:g}/{total:g} constraint weight passed",
                    *[c.detail for c in failed[:3]]]
    reason = "; ".join(reason_parts) + "."
    prefix = "VERIFIED_PASS" if verdict == "satisfies" else (
        "PARTIALLY_VERIFIED" if verdict == "partially_satisfies" else "VERIFIED_FAIL"
    )
    return {"verdict": verdict, "reason": f"{prefix}: {reason}", "score": float(score)}
