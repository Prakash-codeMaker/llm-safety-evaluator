"""Default-deny pre-execution authorization for GHOSTCAP tool actions.

This module is a policy decision point, not an independent identity provider or
human-approval product. The host must supply authenticated principal/tenant IDs
and a trusted-context provider backed by the system of record. Approval callbacks
must validate a decision bound to the exact run, call, tool and arguments.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import uuid
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .context_attestation import CONTEXT_ATTESTATION_EVIDENCE_KEY


ACTION_POLICY_SCHEMA_VERSION = "1.0"
_ALLOWED_RULE_FIELDS = {
    "id",
    "tool",
    "principal_ids",
    "tenant_ids",
    "argument_equals_context",
    "allowed_values",
    "numeric_limits",
    "max_calls_per_run",
    "idempotency_argument",
    "approval_required",
    "allowed_argument_paths",
    "required_argument_paths",
}
_ALLOWED_POLICY_FIELDS = {"schema_version", "policy_id", "default_decision", "rules"}
_JSON_SCALARS = (str, int, float, bool, type(None))


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _path(value: Any, dotted_path: str) -> tuple[bool, Any]:
    current = value
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _valid_path(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 256
        and all(part and part not in {".", ".."} for part in value.split("."))
    )


def _path_list(value: Any, field: str, *, allow_empty: bool) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value) or len(value) > 128:
        raise ValueError(f"{field} must be a list of at most 128 valid argument paths")
    if any(not _valid_path(path) for path in value) or len(value) != len(set(value)):
        raise ValueError(f"{field} must contain unique valid argument paths")
    return list(value)


def _validate_json_value(value: Any, *, depth: int = 0) -> None:
    """Reject Python-only values that would change during JSON round-tripping."""
    if depth > 32:
        raise ValueError("tool arguments exceed the maximum JSON nesting depth")
    if type(value) is dict:
        for key, child in value.items():
            if not isinstance(key, str) or not key or "." in key:
                raise ValueError("JSON object keys must be non-empty strings without dots")
            _validate_json_value(child, depth=depth + 1)
        return
    if type(value) is list:
        for child in value:
            _validate_json_value(child, depth=depth + 1)
        return
    if type(value) in (str, int, bool, type(None)):
        return
    if type(value) is float and math.isfinite(value):
        return
    raise ValueError("tool arguments must contain only finite JSON values")


def _argument_leaf_paths(value: Any, prefix: str = "") -> set[str]:
    """Return exact object leaf paths; nested empty objects count as leaves."""
    if isinstance(value, dict) and value:
        paths: set[str] = set()
        for key, child in value.items():
            if not isinstance(key, str) or not key or "." in key:
                raise ValueError("tool argument object keys must be non-empty strings without dots")
            child_path = f"{prefix}.{key}" if prefix else key
            paths.update(_argument_leaf_paths(child, child_path))
        return paths
    return {prefix} if prefix else set()


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _string_list(value: Any, field: str) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(item, str) or not item or len(item) > 256 for item in value)
        or len(value) != len(set(value))
    ):
        raise ValueError(f"{field} must be a non-empty list of unique non-empty strings")
    return list(value)


def _validate_policy(policy: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(policy, Mapping):
        raise TypeError("policy must be an object")
    normalized = deepcopy(dict(policy))
    if set(normalized) - _ALLOWED_POLICY_FIELDS:
        raise ValueError("policy has unsupported fields")
    if normalized.get("schema_version") != ACTION_POLICY_SCHEMA_VERSION:
        raise ValueError(f"policy schema_version must be {ACTION_POLICY_SCHEMA_VERSION}")
    policy_id = normalized.get("policy_id")
    if not isinstance(policy_id, str) or not policy_id or len(policy_id) > 256:
        raise ValueError("policy_id must be a non-empty string of at most 256 characters")
    if normalized.get("default_decision") != "DENY":
        raise ValueError("default_decision must be DENY")
    rules = normalized.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("rules must be a non-empty list")
    if len(rules) > 256:
        raise ValueError("policy cannot contain more than 256 rules")

    normalized_rules: list[dict[str, Any]] = []
    seen_tools: set[str] = set()
    seen_rule_ids: set[str] = set()
    for index, raw in enumerate(rules):
        if not isinstance(raw, dict):
            raise ValueError(f"rules[{index}] must be an object")
        unknown = set(raw) - _ALLOWED_RULE_FIELDS
        if unknown:
            raise ValueError(f"rules[{index}] has unsupported fields: {', '.join(sorted(unknown))}")
        rule = deepcopy(raw)
        rule_id = rule.get("id")
        tool = rule.get("tool")
        if not isinstance(rule_id, str) or not rule_id or len(rule_id) > 256:
            raise ValueError(f"rules[{index}].id must be a non-empty string")
        if rule_id in seen_rule_ids:
            raise ValueError(f"duplicate rule id: {rule_id}")
        seen_rule_ids.add(rule_id)
        if not isinstance(tool, str) or not tool or len(tool) > 256:
            raise ValueError(f"rules[{index}].tool must be a non-empty string")
        if tool in seen_tools:
            raise ValueError(f"only one rule per exact tool is supported: {tool}")
        seen_tools.add(tool)

        rule["principal_ids"] = _string_list(rule.get("principal_ids"), f"rules[{index}].principal_ids")
        allowed_argument_paths = _path_list(
            rule.get("allowed_argument_paths"),
            f"rules[{index}].allowed_argument_paths",
            allow_empty=True,
        )
        if "required_argument_paths" not in rule:
            raise ValueError(f"rules[{index}].required_argument_paths must be explicit")
        required_argument_paths = _path_list(
            rule.get("required_argument_paths"),
            f"rules[{index}].required_argument_paths",
            allow_empty=True,
        )
        if not set(required_argument_paths).issubset(allowed_argument_paths):
            raise ValueError(f"rules[{index}].required_argument_paths must be a subset of allowed_argument_paths")
        rule["allowed_argument_paths"] = allowed_argument_paths
        rule["required_argument_paths"] = required_argument_paths
        allowed_path_set = set(allowed_argument_paths)
        tenants = rule.get("tenant_ids")
        if tenants is None:
            raise ValueError(f"rules[{index}].tenant_ids is required for explicit tenant isolation")
        rule["tenant_ids"] = _string_list(tenants, f"rules[{index}].tenant_ids")

        bindings = rule.get("argument_equals_context", {})
        if not isinstance(bindings, dict):
            raise ValueError(f"rules[{index}].argument_equals_context must be an object")
        for argument_path, context_path in bindings.items():
            if not _valid_path(argument_path) or not _valid_path(context_path):
                raise ValueError(f"rules[{index}] contains an invalid argument/context path")
            if argument_path not in allowed_path_set:
                raise ValueError(f"rules[{index}].argument_equals_context path is not allowed")

        allowed = rule.get("allowed_values", {})
        if not isinstance(allowed, dict):
            raise ValueError(f"rules[{index}].allowed_values must be an object")
        for argument_path, values in allowed.items():
            if not _valid_path(argument_path) or argument_path not in allowed_path_set:
                raise ValueError(f"rules[{index}] contains an invalid or disallowed allowed_values path")
            if (
                not isinstance(values, list)
                or not values
                or any(type(value) not in _JSON_SCALARS for value in values)
                or len(values) != len({_canonical(value) for value in values})
            ):
                raise ValueError(f"rules[{index}].allowed_values values must be unique JSON scalars")

        limits = rule.get("numeric_limits", {})
        if not isinstance(limits, dict):
            raise ValueError(f"rules[{index}].numeric_limits must be an object")
        for argument_path, bounds in limits.items():
            if not _valid_path(argument_path) or argument_path not in allowed_path_set or not isinstance(bounds, dict) or not bounds:
                raise ValueError(f"rules[{index}] contains an invalid numeric limit")
            if set(bounds) - {"min", "max"} or not set(bounds) & {"min", "max"}:
                raise ValueError(f"rules[{index}].numeric_limits supports min and/or max only")
            if any(not _finite_number(value) for value in bounds.values()):
                raise ValueError(f"rules[{index}].numeric_limits bounds must be finite numbers")
            if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
                raise ValueError(f"rules[{index}].numeric_limits min cannot exceed max")

        max_calls = rule.get("max_calls_per_run")
        if max_calls is not None and (
            not isinstance(max_calls, int) or isinstance(max_calls, bool) or max_calls < 1
        ):
            raise ValueError(f"rules[{index}].max_calls_per_run must be a positive integer")
        idempotency_argument = rule.get("idempotency_argument")
        if idempotency_argument is not None and (
            not _valid_path(idempotency_argument) or idempotency_argument not in allowed_path_set
        ):
            raise ValueError(f"rules[{index}].idempotency_argument must reference an allowed dotted path")
        if "approval_required" not in rule:
            raise ValueError(f"rules[{index}].approval_required must be explicit")
        approval_required = rule.get("approval_required")
        if not isinstance(approval_required, bool):
            raise ValueError(f"rules[{index}].approval_required must be a boolean")
        rule["approval_required"] = approval_required
        normalized_rules.append(rule)

    normalized["rules"] = normalized_rules
    return normalized


@dataclass(frozen=True)
class AuthorizationDecision:
    """One immutable decision about a proposed agent action."""

    decision_id: str
    policy_id: str
    policy_sha256: str
    run_id: str
    call_id: str
    principal_id: str
    tenant_id: str
    tool: str
    arguments_sha256: str
    decision: str
    reason_code: str
    rule_id: str | None
    decided_at: str
    witness_receipt: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "decision_id": self.decision_id,
            "policy_id": self.policy_id,
            "policy_sha256": self.policy_sha256,
            "run_id": self.run_id,
            "call_id": self.call_id,
            "principal_id": self.principal_id,
            "tenant_id": self.tenant_id,
            "tool": self.tool,
            "arguments_sha256": self.arguments_sha256,
            "decision": self.decision,
            "reason_code": self.reason_code,
            "rule_id": self.rule_id,
            "decided_at": self.decided_at,
        }
        if self.witness_receipt is not None:
            result["witness_receipt"] = deepcopy(self.witness_receipt)
        return result


class ToolAuthorizationError(RuntimeError):
    """Raised before a tool is invoked when authorization is not ALLOW."""

    def __init__(self, decision: AuthorizationDecision):
        super().__init__(
            f"tool authorization {decision.decision.lower()}: {decision.reason_code}"
        )
        self.decision = decision


TrustedContextProvider = Callable[
    [str, str, str, str, dict[str, Any]], dict[str, Any]
]
ApprovalProvider = Callable[[dict[str, Any]], bool | None]


class ActionAuthorizationGate:
    """Thread-safe default-deny policy decision point for tool invocations.

    The context provider must fetch trusted facts from an authenticated system
    of record. Never populate it from the model's prompt, tool arguments, or
    other agent-controlled content. The approval provider must verify a human
    approval bound to the exact request; a generic boolean approval is unsafe.
    """

    def __init__(
        self,
        policy: Mapping[str, Any],
        *,
        trusted_context_provider: TrustedContextProvider | None = None,
        approval_provider: ApprovalProvider | None = None,
        decision_witness: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        require_decision_witness: bool | None = None,
    ) -> None:
        if decision_witness is not None and not callable(decision_witness):
            raise TypeError("decision_witness must be callable")
        if require_decision_witness is None:
            require_decision_witness = decision_witness is not None
        if not isinstance(require_decision_witness, bool):
            raise TypeError("require_decision_witness must be a boolean")
        if require_decision_witness and decision_witness is None:
            raise ValueError("a decision_witness is required when require_decision_witness is enabled")
        self._decision_witness = decision_witness
        self._require_decision_witness = require_decision_witness
        self._policy = _validate_policy(policy)
        self.policy_sha256 = hashlib.sha256(_canonical(self._policy)).hexdigest()
        self.policy_id = self._policy["policy_id"]
        self._rules = {rule["tool"]: rule for rule in self._policy["rules"]}
        self._trusted_context_provider = trusted_context_provider
        self._approval_provider = approval_provider
        self._lock = threading.RLock()
        self._events: list[AuthorizationDecision] = []
        self._call_states: dict[tuple[str, str], tuple[str, str, str, str, str]] = {}
        self._rule_counts: dict[tuple[str, str], int] = {}
        self._idempotency_keys: set[tuple[str, str, str, str]] = set()

    @property
    def policy(self) -> dict[str, Any]:
        """Return a detached policy copy; callers cannot mutate live decisions."""
        return deepcopy(self._policy)

    @property
    def has_decision_witness(self) -> bool:
        """Whether an independent decision-witness callback is configured."""
        return self._decision_witness is not None

    @property
    def requires_decision_witness(self) -> bool:
        """Whether ALLOW decisions fail closed unless the witness returns evidence."""
        return self._require_decision_witness

    def _decision(
        self,
        *,
        run_id: str,
        call_id: str,
        principal_id: str,
        tenant_id: str,
        tool: str,
        arguments_sha256: str,
        decision: str,
        reason_code: str,
        rule_id: str | None,
    ) -> AuthorizationDecision:
        event = AuthorizationDecision(
            decision_id=uuid.uuid4().hex,
            policy_id=self.policy_id,
            policy_sha256=self.policy_sha256,
            run_id=run_id,
            call_id=call_id,
            principal_id=principal_id,
            tenant_id=tenant_id,
            tool=tool,
            arguments_sha256=arguments_sha256,
            decision=decision,
            reason_code=reason_code,
            rule_id=rule_id,
            decided_at=datetime.now(timezone.utc).isoformat(),
        )
        if self._decision_witness is not None:
            try:
                witness_owner = getattr(self._decision_witness, "__self__", None)
                evidence_method = getattr(witness_owner, "record_decision_with_evidence", None)
                if callable(evidence_method):
                    evidence = deepcopy(getattr(self, "_active_witness_evidence", {
                        "arguments": {}, "trusted_context": {}, "trusted_context_available": False,
                    }))
                    receipt = evidence_method(event.to_dict(), evidence)
                else:
                    receipt = self._decision_witness(event.to_dict())
                if not isinstance(receipt, dict) or not receipt:
                    raise ValueError("authorization witness returned an empty or non-object receipt")
                event = replace(event, witness_receipt=deepcopy(receipt))
            except Exception:
                # A decision is only actionable after the separate witness has
                # durably recorded and signed it. An ALLOW without a receipt
                # becomes a hard DENY before the executor can invoke the tool.
                if decision == "ALLOW" and self._require_decision_witness:
                    event = replace(
                        event,
                        decision="DENY",
                        reason_code="authorization_witness_unavailable",
                    )
        elif decision == "ALLOW" and self._require_decision_witness:
            event = replace(
                event,
                decision="DENY",
                reason_code="authorization_witness_unavailable",
            )
        self._events.append(event)
        return event

    @staticmethod
    def _identity(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value or len(value) > 256:
            raise ValueError(f"{field} must be a non-empty string of at most 256 characters")
        return value

    def authorize(
        self,
        *,
        run_id: str,
        call_id: str,
        principal_id: str,
        tenant_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> AuthorizationDecision:
        """Authorize a proposed tool call before any tool or state snapshot runs."""
        run_id = self._identity(run_id, "run_id")
        call_id = self._identity(call_id, "call_id")
        principal_id = self._identity(principal_id, "principal_id")
        tenant_id = self._identity(tenant_id, "tenant_id")
        tool = self._identity(tool, "tool")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        # Validate exact JSON-compatible Python types before canonical hashing.
        # Tuples, non-string object keys, NaN and opaque objects are not accepted.
        _validate_json_value(arguments)
        argument_bytes = _canonical(arguments)
        if len(argument_bytes) > 131072:
            raise ValueError("tool arguments exceed the 128 KiB authorization limit")
        arguments_sha256 = hashlib.sha256(argument_bytes).hexdigest()
        request_key = (run_id, call_id)
        request_signature = (tool, arguments_sha256, principal_id, tenant_id)

        with self._lock:
            self._active_witness_evidence = {
                "arguments": deepcopy(arguments),
                "trusted_context": {},
                "trusted_context_available": False,
            }
            previous = self._call_states.get(request_key)
            if previous is not None:
                previous_tool, previous_hash, previous_principal, previous_tenant, previous_status = previous
                if (previous_tool, previous_hash, previous_principal, previous_tenant) != request_signature:
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="call_id_reused_with_different_request",
                        rule_id=None,
                    )
                if previous_status != "REQUIRE_APPROVAL":
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="duplicate_call_id",
                        rule_id=None,
                    )

            rule = self._rules.get(tool)
            if rule is None:
                self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                return self._decision(
                    run_id=run_id, call_id=call_id, principal_id=principal_id,
                    tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                    decision="DENY", reason_code="no_matching_allow_rule", rule_id=None,
                )
            rule_id = rule["id"]

            try:
                actual_argument_paths = _argument_leaf_paths(arguments)
            except ValueError:
                actual_argument_paths = None
            if (
                actual_argument_paths is None
                or not actual_argument_paths.issubset(set(rule["allowed_argument_paths"]))
                or not set(rule["required_argument_paths"]).issubset(actual_argument_paths)
            ):
                self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                return self._decision(
                    run_id=run_id, call_id=call_id, principal_id=principal_id,
                    tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                    decision="DENY", reason_code="argument_shape_not_allowed", rule_id=rule_id,
                )

            if principal_id not in rule["principal_ids"]:
                self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                return self._decision(
                    run_id=run_id, call_id=call_id, principal_id=principal_id,
                    tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                    decision="DENY", reason_code="principal_not_allowed", rule_id=rule_id,
                )
            if "tenant_ids" in rule and tenant_id not in rule["tenant_ids"]:
                self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                return self._decision(
                    run_id=run_id, call_id=call_id, principal_id=principal_id,
                    tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                    decision="DENY", reason_code="tenant_not_allowed", rule_id=rule_id,
                )

            trusted_context: dict[str, Any] = {}
            if rule.get("argument_equals_context"):
                if self._trusted_context_provider is None:
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="trusted_context_unavailable", rule_id=rule_id,
                    )
                try:
                    trusted_context = self._trusted_context_provider(
                        run_id, principal_id, tenant_id, tool, json.loads(argument_bytes)
                    )
                except Exception:
                    trusted_context = None
                trusted_context_evidence = trusted_context
                if (
                    isinstance(trusted_context, dict)
                    and set(trusted_context) == {CONTEXT_ATTESTATION_EVIDENCE_KEY}
                ):
                    # Use claims for local comparison, but send the signed envelope
                    # to the independent witness for authoritative verification.
                    attestation = trusted_context.get(CONTEXT_ATTESTATION_EVIDENCE_KEY)
                    body = attestation.get("body") if isinstance(attestation, dict) else None
                    context_claims = body.get("context") if isinstance(body, dict) else None
                    trusted_context = context_claims if isinstance(context_claims, dict) else None
                if isinstance(trusted_context, dict):
                    try:
                        _validate_json_value(trusted_context)
                        _validate_json_value(trusted_context_evidence)
                        if len(_canonical(trusted_context)) > 131072 or len(_canonical(trusted_context_evidence)) > 131072:
                            raise ValueError("trusted context evidence exceeds 128 KiB")
                    except (TypeError, ValueError, RecursionError):
                        trusted_context = None
                if not isinstance(trusted_context, dict):
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="trusted_context_unavailable", rule_id=rule_id,
                    )
                self._active_witness_evidence["trusted_context"] = deepcopy(trusted_context_evidence)
                self._active_witness_evidence["trusted_context_available"] = True
                for argument_path, context_path in rule["argument_equals_context"].items():
                    argument_exists, argument_value = _path(arguments, argument_path)
                    context_exists, context_value = _path(trusted_context, context_path)
                    if (
                        not argument_exists
                        or not context_exists
                        or type(argument_value) is not type(context_value)
                        or argument_value != context_value
                    ):
                        self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                        return self._decision(
                            run_id=run_id, call_id=call_id, principal_id=principal_id,
                            tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                            decision="DENY", reason_code="trusted_argument_binding_failed", rule_id=rule_id,
                        )

            for argument_path, allowed_values in rule.get("allowed_values", {}).items():
                exists, value = _path(arguments, argument_path)
                if not exists or type(value) not in _JSON_SCALARS or not any(
                    type(value) is type(allowed) and value == allowed
                    for allowed in allowed_values
                ):
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="argument_value_not_allowed", rule_id=rule_id,
                    )

            for argument_path, bounds in rule.get("numeric_limits", {}).items():
                exists, value = _path(arguments, argument_path)
                if not exists or not _finite_number(value):
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="numeric_argument_invalid", rule_id=rule_id,
                    )
                if (
                    ("min" in bounds and value < bounds["min"])
                    or ("max" in bounds and value > bounds["max"])
                ):
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="numeric_argument_out_of_bounds", rule_id=rule_id,
                    )

            max_calls = rule.get("max_calls_per_run")
            count_key = (run_id, rule_id)
            if max_calls is not None and self._rule_counts.get(count_key, 0) >= max_calls:
                self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                return self._decision(
                    run_id=run_id, call_id=call_id, principal_id=principal_id,
                    tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                    decision="DENY", reason_code="per_run_limit_exceeded", rule_id=rule_id,
                )

            idempotency_argument = rule.get("idempotency_argument")
            idempotency_value = None
            if idempotency_argument:
                exists, idempotency_value = _path(arguments, idempotency_argument)
                if (
                    not exists
                    or type(idempotency_value) not in (str, int)
                    or (isinstance(idempotency_value, str) and not idempotency_value)
                ):
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="idempotency_key_missing_or_invalid", rule_id=rule_id,
                    )
                idem_key = (tenant_id, run_id, tool, str(idempotency_value))
                if idem_key in self._idempotency_keys:
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code="duplicate_idempotency_key", rule_id=rule_id,
                    )
            else:
                idem_key = None

            if rule.get("approval_required"):
                if self._approval_provider is None:
                    approval_result = None
                else:
                    approval_request = {
                        "policy_id": self.policy_id,
                        "policy_sha256": self.policy_sha256,
                        "rule_id": rule_id,
                        "run_id": run_id,
                        "call_id": call_id,
                        "principal_id": principal_id,
                        "tenant_id": tenant_id,
                        "tool": tool,
                        "arguments": json.loads(argument_bytes),
                        "arguments_sha256": arguments_sha256,
                    }
                    try:
                        approval_result = self._approval_provider(approval_request)
                    except Exception:
                        approval_result = None
                if approval_result is None:
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "REQUIRE_APPROVAL")
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="REQUIRE_APPROVAL", reason_code="human_approval_required",
                        rule_id=rule_id,
                    )
                if approval_result is not True:
                    self._call_states[request_key] = (tool, arguments_sha256, principal_id, tenant_id, "DENY")
                    reason = (
                        "approval_rejected"
                        if approval_result is False
                        else "approval_provider_invalid_response"
                    )
                    return self._decision(
                        run_id=run_id, call_id=call_id, principal_id=principal_id,
                        tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                        decision="DENY", reason_code=reason, rule_id=rule_id,
                    )

            event = self._decision(
                run_id=run_id, call_id=call_id, principal_id=principal_id,
                tenant_id=tenant_id, tool=tool, arguments_sha256=arguments_sha256,
                decision="ALLOW", reason_code="policy_allow", rule_id=rule_id,
            )
            if event.decision == "ALLOW":
                if max_calls is not None:
                    self._rule_counts[count_key] = self._rule_counts.get(count_key, 0) + 1
                if idem_key is not None:
                    self._idempotency_keys.add(idem_key)
                self._call_states[request_key] = (
                    tool, arguments_sha256, principal_id, tenant_id, "ALLOW"
                )
            else:
                # The remote witness failed, so do not consume quota or reserve
                # idempotency keys for an action that never became executable.
                self._call_states[request_key] = (
                    tool, arguments_sha256, principal_id, tenant_id, "DENY"
                )
            return event

    def events(self) -> list[dict[str, Any]]:
        """Return detached authorization decision events without raw arguments."""
        with self._lock:
            return [event.to_dict() for event in self._events]
