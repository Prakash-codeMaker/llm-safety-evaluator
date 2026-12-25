"""Bounded strict-JSON loading shared by GHOSTCAP command-line tools."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MAX_JSON_NESTING_DEPTH = 100


class DuplicateJSONKeyError(ValueError):
    """Raised when a JSON object repeats a key."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise DuplicateJSONKeyError(f"duplicate JSON object key: {key}")
        value[key] = item
    return value


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def has_excessive_json_nesting(
    raw: bytes,
    *,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
) -> bool:
    """Bound container nesting before parsing, ignoring quoted string contents."""
    if type(raw) is not bytes:
        raise TypeError("raw JSON input must be bytes")
    if type(max_depth) is not int or max_depth < 1:
        raise ValueError("max_depth must be a positive integer")

    depth = 0
    in_string = False
    escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 92:  # Backslash
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("{"), ord("[")):
            depth += 1
            if depth > max_depth:
                return True
        elif byte in (ord("}"), ord("]")) and depth:
            depth -= 1
    return False


def load_strict_json_bytes(
    raw: bytes,
    *,
    max_bytes: int,
    source: str = "JSON input",
) -> Any:
    """Decode bounded UTF-8 JSON with duplicate-key, constant and depth checks."""
    if type(raw) is not bytes:
        raise TypeError("raw JSON input must be bytes")
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    if len(raw) > max_bytes:
        raise ValueError(f"{source}: exceeds the {max_bytes}-byte input limit")
    if has_excessive_json_nesting(raw):
        raise ValueError(
            f"{source}: exceeds the maximum JSON container nesting depth of "
            f"{MAX_JSON_NESTING_DEPTH}"
        )
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except RecursionError as exc:
        # Preserve the bounded input-error contract even if an embedding
        # application configures an unusually low interpreter recursion limit.
        raise ValueError(f"{source}: JSON decoder recursion limit exceeded") from exc
    stack = [value]
    while stack:
        current = stack.pop()
        if type(current) is str:
            try:
                current.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError(f"{source}: JSON strings must contain valid Unicode scalar values") from exc
        elif type(current) is list:
            stack.extend(current)
        elif type(current) is dict:
            for key, item in current.items():
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError as exc:
                    raise ValueError(
                        f"{source}: JSON object keys must contain valid Unicode scalar values"
                    ) from exc
                stack.append(item)
    return value


def read_strict_json(path: Path, *, max_bytes: int) -> Any:
    """Read at most max_bytes + 1 bytes, then parse as strict bounded JSON."""
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    return load_strict_json_bytes(raw, max_bytes=max_bytes, source=str(path))
