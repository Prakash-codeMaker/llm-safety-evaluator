"""Independent verification of signed GHOSTCAP authorization policy snapshots.

This module intentionally implements a small, separately maintained policy
interpreter. It does not import or call ActionAuthorizationGate's validator or
decision function. Its purpose is to let a separately operated witness verify
that a proposed decision follows a policy snapshot pinned by that witness.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from copy import deepcopy
from typing import Any, Mapping

from .context_attestation import CONTEXT_ATTESTATION_EVIDENCE_KEY

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


POLICY_BUNDLE_SCHEMA = "ghostcap-policy-bundle-ed25519-v1"
POLICY_VERIFIED_DECISION = "ghostcap-authorization-decision-policy-verified-v2"
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_PATH_PART = re.compile(r"^[^.\s]{1,128}$")
_POLICY_FIELDS = {"schema_version", "policy_id", "default_decision", "rules"}
_RULE_FIELDS = {
    "id", "tool", "principal_ids", "tenant_ids", "argument_equals_context",
    "allowed_values", "numeric_limits", "max_calls_per_run",
    "idempotency_argument", "approval_required", "allowed_argument_paths",
    "required_argument_paths",
}
_JSON_SCALARS = (str, int, float, bool, type(None))


class PolicyBundleError(ValueError):
    """A policy bundle is malformed, untrusted, or does not match its digest."""


class PolicyDecisionMismatch(PolicyBundleError):
    """The runtime's decision differs from independent policy evaluation."""


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _private_key(value: str | bytes) -> Ed25519PrivateKey:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise PolicyBundleError("policy issuer key must be Ed25519")
    return key


def _public_key(value: str | bytes) -> Ed25519PublicKey:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise PolicyBundleError("pinned policy issuer key must be Ed25519")
    return key


def _valid_path(path: Any) -> bool:
    return (
        type(path) is str and bool(path) and len(path) <= 256
        and all(_PATH_PART.fullmatch(part) for part in path.split("."))
    )


def _string_list(value: Any, field: str) -> list[str]:
    if (
        type(value) is not list or not value
        or any(type(item) is not str or not item or len(item) > 256 for item in value)
        or len(value) != len(set(value))
    ):
        raise PolicyBundleError(f"{field} must be a unique non-empty string list")
    return list(value)


def _path_list(value: Any, field: str) -> list[str]:
    if (
        type(value) is not list or len(value) > 128
        or any(not _valid_path(item) for item in value)
        or len(value) != len(set(value))
    ):
        raise PolicyBundleError(f"{field} must be a list of unique dotted paths")
    return list(value)


def validate_policy_snapshot(policy: Any) -> dict[str, Any]:
    """Validate the signed v1 policy schema independently of the runtime gate."""
    if type(policy) is not dict or set(policy) != _POLICY_FIELDS:
        raise PolicyBundleError("policy snapshot has missing or unsupported top-level fields")
    clean = deepcopy(policy)
    if clean.get("schema_version") != "1.0":
        raise PolicyBundleError("unsupported policy schema version")
    if type(clean.get("policy_id")) is not str or not clean["policy_id"] or len(clean["policy_id"]) > 256:
        raise PolicyBundleError("policy_id is invalid")
    if clean.get("default_decision") != "DENY":
        raise PolicyBundleError("policy must be default-deny")
    rules = clean.get("rules")
    if type(rules) is not list or not rules or len(rules) > 256:
        raise PolicyBundleError("policy must contain between 1 and 256 rules")

    seen_tools: set[str] = set()
    seen_ids: set[str] = set()
    normalized_rules = []
    for index, raw in enumerate(rules):
        if type(raw) is not dict or set(raw) - _RULE_FIELDS:
            raise PolicyBundleError(f"rule {index} contains unsupported fields")
        rule = deepcopy(raw)
        rule_id, tool = rule.get("id"), rule.get("tool")
        if type(rule_id) is not str or not rule_id or len(rule_id) > 256 or rule_id in seen_ids:
            raise PolicyBundleError(f"rule {index} has an invalid or duplicate id")
        if type(tool) is not str or not tool or len(tool) > 256 or tool in seen_tools:
            raise PolicyBundleError(f"rule {index} has an invalid or duplicate tool")
        seen_ids.add(rule_id)
        seen_tools.add(tool)
        rule["principal_ids"] = _string_list(rule.get("principal_ids"), f"rules[{index}].principal_ids")
        rule["tenant_ids"] = _string_list(rule.get("tenant_ids"), f"rules[{index}].tenant_ids")
        allowed_paths = _path_list(rule.get("allowed_argument_paths"), f"rules[{index}].allowed_argument_paths")
        required_paths = _path_list(rule.get("required_argument_paths"), f"rules[{index}].required_argument_paths")
        if not set(required_paths).issubset(set(allowed_paths)):
            raise PolicyBundleError(f"rule {index} requires a path that is not allowed")
        rule["allowed_argument_paths"] = allowed_paths
        rule["required_argument_paths"] = required_paths

        bindings = rule.get("argument_equals_context", {})
        if type(bindings) is not dict:
            raise PolicyBundleError(f"rule {index} context bindings must be an object")
        for arg_path, ctx_path in bindings.items():
            if not _valid_path(arg_path) or not _valid_path(ctx_path) or arg_path not in allowed_paths:
                raise PolicyBundleError(f"rule {index} contains an invalid context binding")

        allowed_values = rule.get("allowed_values", {})
        if type(allowed_values) is not dict:
            raise PolicyBundleError(f"rule {index} allowed_values must be an object")
        for arg_path, values in allowed_values.items():
            if (
                not _valid_path(arg_path) or arg_path not in allowed_paths
                or type(values) is not list or not values
                or any(type(item) not in _JSON_SCALARS for item in values)
                or len({canonical_json(item) for item in values}) != len(values)
            ):
                raise PolicyBundleError(f"rule {index} has invalid allowed_values")

        limits = rule.get("numeric_limits", {})
        if type(limits) is not dict:
            raise PolicyBundleError(f"rule {index} numeric_limits must be an object")
        for arg_path, bounds in limits.items():
            if (
                not _valid_path(arg_path) or arg_path not in allowed_paths
                or type(bounds) is not dict or not bounds
                or set(bounds) - {"min", "max"} or not set(bounds) & {"min", "max"}
            ):
                raise PolicyBundleError(f"rule {index} has invalid numeric bounds")
            for bound in bounds.values():
                if type(bound) not in (int, float) or not math.isfinite(float(bound)):
                    raise PolicyBundleError(f"rule {index} numeric bounds must be finite")
            if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
                raise PolicyBundleError(f"rule {index} minimum exceeds maximum")

        max_calls = rule.get("max_calls_per_run")
        if max_calls is not None and (type(max_calls) is not int or max_calls < 1):
            raise PolicyBundleError(f"rule {index} max_calls_per_run must be a positive integer")
        idem_path = rule.get("idempotency_argument")
        if idem_path is not None and (not _valid_path(idem_path) or idem_path not in allowed_paths):
            raise PolicyBundleError(f"rule {index} idempotency path is invalid")
        if type(rule.get("approval_required")) is not bool:
            raise PolicyBundleError(f"rule {index} approval_required must be explicit boolean")
        normalized_rules.append(rule)

    clean["rules"] = normalized_rules
    canonical_json(clean)
    return clean


def create_signed_policy_bundle(
    policy: Mapping[str, Any],
    *,
    issuer_id: str,
    key_id: str,
    private_key_pem: str | bytes,
) -> dict[str, Any]:
    """Create a policy bundle; keep the private key only with the policy issuer."""
    if type(issuer_id) is not str or not issuer_id or len(issuer_id) > 128:
        raise PolicyBundleError("issuer_id is invalid")
    if type(key_id) is not str or not key_id or len(key_id) > 128:
        raise PolicyBundleError("key_id is invalid")
    normalized = validate_policy_snapshot(dict(policy))
    body = {
        "schema": POLICY_BUNDLE_SCHEMA,
        "issuer_id": issuer_id,
        "key_id": key_id,
        "policy": normalized,
        "policy_sha256": sha256_json(normalized),
    }
    signature = _private_key(private_key_pem).sign(canonical_json(body))
    body["signature"] = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return body


def verify_signed_policy_bundle(
    bundle: Any,
    *,
    trusted_policy_issuers: Mapping[str, Mapping[str, str | bytes]],
) -> dict[str, Any]:
    """Verify bundle signature against an out-of-band issuer/key pin."""
    expected_fields = {"schema", "issuer_id", "key_id", "policy", "policy_sha256", "signature"}
    if type(bundle) is not dict or set(bundle) != expected_fields:
        raise PolicyBundleError("policy bundle has missing or unsupported fields")
    if bundle.get("schema") != POLICY_BUNDLE_SCHEMA:
        raise PolicyBundleError("unsupported policy bundle schema")
    issuer_id, key_id = bundle.get("issuer_id"), bundle.get("key_id")
    if type(issuer_id) is not str or type(key_id) is not str:
        raise PolicyBundleError("policy bundle issuer or key ID is invalid")
    issuer_keys = trusted_policy_issuers.get(issuer_id)
    if not isinstance(issuer_keys, Mapping) or key_id not in issuer_keys:
        raise PolicyBundleError("policy bundle issuer or key is not pinned by this witness")
    policy = validate_policy_snapshot(bundle.get("policy"))
    digest = sha256_json(policy)
    if bundle.get("policy_sha256") != digest:
        raise PolicyBundleError("policy bundle digest does not match its snapshot")
    signature_text = bundle.get("signature")
    if type(signature_text) is not str or not (80 <= len(signature_text) <= 100):
        raise PolicyBundleError("policy bundle signature is malformed")
    try:
        signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        signed_body = {key: value for key, value in bundle.items() if key != "signature"}
        _public_key(issuer_keys[key_id]).verify(signature, canonical_json(signed_body))
    except Exception as exc:
        raise PolicyBundleError("policy bundle signature verification failed") from exc
    return {
        "issuer_id": issuer_id,
        "key_id": key_id,
        "policy": policy,
        "policy_sha256": digest,
    }


def _path(value: Any, dotted_path: str) -> tuple[bool, Any]:
    current = value
    for part in dotted_path.split("."):
        if type(current) is not dict or part not in current:
            return False, None
        current = current[part]
    return True, current


def _leaf_paths(value: Any, prefix: str = "") -> set[str]:
    if type(value) is dict and value:
        found: set[str] = set()
        for key, child in value.items():
            if type(key) is not str or not key or "." in key:
                raise PolicyBundleError("argument keys must be non-empty strings without dots")
            item = f"{prefix}.{key}" if prefix else key
            found.update(_leaf_paths(child, item))
        return found
    return {prefix} if prefix else set()


def _validate_evidence_json(value: Any, depth: int = 0) -> None:
    if depth > 32:
        raise PolicyBundleError("evaluation evidence is too deeply nested")
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str or not key or "." in key:
                raise PolicyBundleError("evidence object keys must be non-empty strings without dots")
            _validate_evidence_json(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _validate_evidence_json(child, depth + 1)
    elif type(value) in (str, int, bool, type(None)):
        return
    elif type(value) is float and math.isfinite(value):
        return
    else:
        raise PolicyBundleError("evaluation evidence contains a non-JSON value")


def independently_evaluate(
    policy: Mapping[str, Any],
    decision: Mapping[str, Any],
    evidence: Mapping[str, Any],
    *,
    prior_call: Mapping[str, Any] | None = None,
    run_call_count: int = 0,
    idempotency_seen: bool = False,
) -> tuple[str, str, str | None, str | int | None]:
    """Recompute decision from signed policy and evidence, without runtime code.

    Returns (decision, reason_code, rule_id, idempotency_value). This deliberately
    does not accept a bare approval boolean: approval-required rules remain
    REQUIRE_APPROVAL until a separate signed one-time approval protocol exists.
    """
    snapshot = validate_policy_snapshot(dict(policy))
    if type(decision) is not dict or type(evidence) is not dict:
        raise PolicyBundleError("decision and evaluation evidence must be objects")
    if set(evidence) != {"arguments", "trusted_context", "trusted_context_available"}:
        raise PolicyBundleError("evaluation evidence has unsupported or missing fields")
    arguments = evidence.get("arguments")
    context_evidence = evidence.get("trusted_context")
    context_available = evidence.get("trusted_context_available")
    if type(arguments) is not dict or type(context_evidence) is not dict or type(context_available) is not bool:
        raise PolicyBundleError("arguments, trusted_context, and context availability must be valid")
    _validate_evidence_json(arguments)
    _validate_evidence_json(context_evidence)
    if len(canonical_json(arguments)) > 131072 or len(canonical_json(context_evidence)) > 131072:
        raise PolicyBundleError("evaluation evidence exceeds the 128 KiB per-object limit")
    if set(context_evidence) == {CONTEXT_ATTESTATION_EVIDENCE_KEY}:
        envelope = context_evidence.get(CONTEXT_ATTESTATION_EVIDENCE_KEY)
        body = envelope.get("body") if type(envelope) is dict else None
        context = body.get("context") if type(body) is dict else None
        if type(context) is not dict:
            raise PolicyBundleError("signed context evidence is malformed")
    else:
        context = context_evidence
    _validate_evidence_json(context)
    if len(canonical_json(context)) > 131072:
        raise PolicyBundleError("trusted context exceeds the 128 KiB limit")
    if hashlib.sha256(canonical_json(arguments)).hexdigest() != decision.get("arguments_sha256"):
        raise PolicyBundleError("argument evidence does not match the decision digest")

    run_id, call_id = decision.get("run_id"), decision.get("call_id")
    principal_id, tenant_id = decision.get("principal_id"), decision.get("tenant_id")
    tool = decision.get("tool")
    if prior_call is not None:
        same_request = (
            prior_call.get("tool") == tool
            and prior_call.get("arguments_sha256") == decision.get("arguments_sha256")
            and prior_call.get("principal_id") == principal_id
            and prior_call.get("tenant_id") == tenant_id
        )
        if not same_request:
            return "DENY", "call_id_reused_with_different_request", None, None
        if prior_call.get("status") != "REQUIRE_APPROVAL":
            return "DENY", "duplicate_call_id", None, None

    rule = next((item for item in snapshot["rules"] if item["tool"] == tool), None)
    if rule is None:
        return "DENY", "no_matching_allow_rule", None, None
    rule_id = rule["id"]

    actual_paths = _leaf_paths(arguments)
    if (
        not actual_paths.issubset(set(rule["allowed_argument_paths"]))
        or not set(rule["required_argument_paths"]).issubset(actual_paths)
    ):
        return "DENY", "argument_shape_not_allowed", rule_id, None
    if principal_id not in rule["principal_ids"]:
        return "DENY", "principal_not_allowed", rule_id, None
    if tenant_id not in rule["tenant_ids"]:
        return "DENY", "tenant_not_allowed", rule_id, None

    bindings = rule.get("argument_equals_context", {})
    if bindings and not context_available:
        return "DENY", "trusted_context_unavailable", rule_id, None
    for arg_path, context_path in bindings.items():
        arg_exists, arg_value = _path(arguments, arg_path)
        ctx_exists, ctx_value = _path(context, context_path)
        if not arg_exists or not ctx_exists or type(arg_value) is not type(ctx_value) or arg_value != ctx_value:
            return "DENY", "trusted_argument_binding_failed", rule_id, None

    for arg_path, allowed in rule.get("allowed_values", {}).items():
        exists, value = _path(arguments, arg_path)
        if (
            not exists or type(value) not in _JSON_SCALARS
            or not any(type(value) is type(candidate) and value == candidate for candidate in allowed)
        ):
            return "DENY", "argument_value_not_allowed", rule_id, None

    for arg_path, limits in rule.get("numeric_limits", {}).items():
        exists, value = _path(arguments, arg_path)
        if type(value) not in (int, float) or not math.isfinite(float(value)):
            return "DENY", "numeric_argument_invalid", rule_id, None
        if ("min" in limits and value < limits["min"]) or ("max" in limits and value > limits["max"]):
            return "DENY", "numeric_argument_out_of_bounds", rule_id, None

    max_calls = rule.get("max_calls_per_run")
    if max_calls is not None and run_call_count >= max_calls:
        return "DENY", "per_run_limit_exceeded", rule_id, None

    idempotency_value = None
    idem_path = rule.get("idempotency_argument")
    if idem_path:
        exists, idempotency_value = _path(arguments, idem_path)
        if (
            not exists or type(idempotency_value) not in (str, int)
            or (type(idempotency_value) is str and not idempotency_value)
        ):
            return "DENY", "idempotency_key_missing_or_invalid", rule_id, None
        if idempotency_seen:
            return "DENY", "duplicate_idempotency_key", rule_id, idempotency_value

    if rule.get("approval_required"):
        return "REQUIRE_APPROVAL", "human_approval_required", rule_id, idempotency_value
    return "ALLOW", "policy_allow", rule_id, idempotency_value
