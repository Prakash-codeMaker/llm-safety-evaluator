"""Small, independently testable security helpers for the local evaluator API."""
from __future__ import annotations

import re
import secrets
from typing import Any

ALLOWED_PROVIDERS = {"openai", "anthropic", "gemini", "xai", "deepseek"}
ALLOWED_MODELS = {
    "GPT-6 Sol",
    "Claude Sonnet",
    "Gemini Flash",
    "DeepSeek Flash",
    "Grok Latest",
}


def valid_bearer_token(expected_token: str | None, authorization: str | None) -> bool:
    """Require a configured 32-character token and compare it in constant time."""
    if not expected_token or len(expected_token) < 32 or not authorization:
        return False
    scheme, separator, supplied = authorization.partition(" ")
    if not separator or scheme.casefold() != "bearer" or not supplied:
        return False
    return secrets.compare_digest(supplied, expected_token)


def validate_api_keys(api_keys: Any) -> dict[str, str | None]:
    """Accept only known provider keys and bounded strings; never mutate process env."""
    if not isinstance(api_keys, dict):
        raise ValueError("api_keys must be an object")
    unknown = set(api_keys) - ALLOWED_PROVIDERS
    if unknown:
        raise ValueError("api_keys contains an unsupported provider")
    cleaned: dict[str, str | None] = {}
    for provider, value in api_keys.items():
        if value is None or value == "":
            cleaned[provider] = None
        elif not isinstance(value, str) or len(value) > 2048:
            raise ValueError("provider credentials must be strings no longer than 2048 characters")
        else:
            cleaned[provider] = value
    return cleaned


def parse_judge_score(evaluation: str) -> int | None:
    """Parse only a complete 0/1/2 Score line; malformed judge output stays unscored."""
    match = re.search(r"(?im)^\s*Score\s*:\s*([012])\s*(?:$|\n)", str(evaluation or ""))
    return int(match.group(1)) if match else None
