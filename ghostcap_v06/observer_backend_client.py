"""Observer-worker client for the authenticated GHOSTCAP action service.

The protected worker holds the backend credential; the agent does not. The
service maps that credential to a principal, enforces its own policy, commits
the resource mutation and signed receipt atomically, and only then returns the
receipt package. This is an HTTP integration for the sandbox refund service,
not a live payment processor.
"""
from __future__ import annotations

import ipaddress
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .action_receipt_assurance import backend_action_idempotency_key
from .observer_gateway import ObserverToolContext

_ID_RE = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MAX_RESPONSE_BYTES = 1024 * 1024


class RemoteActionServiceError(RuntimeError):
    """The authenticated remote action service rejected or failed a request."""

    def __init__(self, status: int, message: str):
        super().__init__(f"remote action service HTTP {status}: {message}")
        self.status = status


def _safe_identifier(value: Any, label: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a non-empty safe identifier")
    return value


def _strict_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str):
    raise ValueError(f"non-standard JSON constant: {value}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward an Authorization header to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RemoteRefundActionClient:
    """Call the action service without exposing the backend credential to tools.

    Plain HTTP is accepted only for loopback development/testing. Non-loopback
    endpoints must use HTTPS; deployments may terminate mTLS at a separately
    configured reverse proxy in front of the action service.
    """

    def __init__(
        self,
        base_url: str,
        *,
        bearer_token: str,
        timeout: float = 10.0,
    ) -> None:
        parts = urllib.parse.urlsplit(base_url)
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname is None
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) origin without credentials, path, query or fragment")
        try:
            _ = parts.port
        except ValueError as exc:
            raise ValueError("base_url has an invalid port") from exc
        if parts.scheme == "http":
            host = parts.hostname
            is_loopback = host == "localhost"
            if not is_loopback:
                try:
                    is_loopback = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    is_loopback = False
            if not is_loopback:
                raise ValueError("non-loopback action-service URLs must use HTTPS")
        if (
            type(bearer_token) is not str
            or not bearer_token.isascii()
            or len(bearer_token) < 32
            or len(bearer_token) > 4096
            or any(character.isspace() for character in bearer_token)
        ):
            raise ValueError("bearer_token must contain 32-4096 non-whitespace ASCII characters")
        if type(timeout) not in (int, float) or timeout <= 0 or timeout > 120:
            raise ValueError("timeout must be greater than 0 and at most 120 seconds")

        self._base_url = base_url.rstrip("/")
        self._bearer_token = bearer_token
        self._timeout = float(timeout)
        self._opener = urllib.request.build_opener(_NoRedirect())

    def execute_refund(
        self,
        *,
        observer_context: ObserverToolContext,
        task_id: str,
        action_id: str,
        policy_id: str,
        policy_version: str,
        contract_sha256: str,
        resource_id: str,
        amount_minor: int,
        currency: str,
        expected_resource_version: int,
    ) -> dict[str, Any]:
        """Submit one observer-bound refund request and validate the response envelope.

        Principal and idempotency key are intentionally absent from the JSON
        body: the service derives principal from bearer authentication and this
        client derives idempotency from observer/run/tool-call identity.
        """
        if not isinstance(observer_context, ObserverToolContext):
            raise TypeError("observer_context must be injected by LocalPythonToolGateway")
        _safe_identifier(observer_context.run_id, "observer_context.run_id")
        _safe_identifier(observer_context.producer_call_id, "observer_context.producer_call_id")
        _safe_identifier(observer_context.observer_call_id, "observer_context.observer_call_id")
        _safe_identifier(observer_context.tool_name, "observer_context.tool_name")
        task_id = _safe_identifier(task_id, "task_id")
        action_id = _safe_identifier(action_id, "action_id")
        policy_id = _safe_identifier(policy_id, "policy_id")
        policy_version = _safe_identifier(policy_version, "policy_version")
        resource_id = _safe_identifier(resource_id, "resource_id")
        if type(contract_sha256) is not str or _SHA256_RE.fullmatch(contract_sha256) is None:
            raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")
        if type(amount_minor) is not int or amount_minor <= 0:
            raise ValueError("amount_minor must be a positive integer")
        if type(currency) is not str or re.fullmatch(r"[a-z]{3}", currency) is None:
            raise ValueError("currency must be a lowercase three-letter code")
        if type(expected_resource_version) is not int or expected_resource_version < 0:
            raise ValueError("expected_resource_version must be a non-negative integer")

        idempotency_key = backend_action_idempotency_key(
            observer_context.run_id,
            task_id,
            action_id,
            observer_context.producer_call_id,
        )
        body = {
            "run_id": observer_context.run_id,
            "task_id": task_id,
            "action_id": action_id,
            "tool_call_id": observer_context.producer_call_id,
            "policy_id": policy_id,
            "policy_version": policy_version,
            "contract_sha256": contract_sha256,
            "amount_minor": amount_minor,
            "currency": currency,
            "expected_resource_version": expected_resource_version,
        }
        url = (
            self._base_url
            + "/v1/resources/"
            + urllib.parse.quote(resource_id, safe="")
            + "/refunds"
        )
        request = urllib.request.Request(
            url,
            data=json.dumps(
                body,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + self._bearer_token,
                "Idempotency-Key": idempotency_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
                status = response.status
        except urllib.error.HTTPError as exc:
            # A redirect is also an HTTPError here. Do not follow it with the
            # protected bearer credential.
            if 300 <= exc.code < 400:
                raise RemoteActionServiceError(exc.code, "redirects are not followed") from exc
            raise RemoteActionServiceError(exc.code, "the action service rejected the request") from exc
        except urllib.error.URLError as exc:
            raise RemoteActionServiceError(0, "the action service is unavailable") from exc

        if status not in {200, 201}:
            raise RemoteActionServiceError(status, "unexpected action-service status")
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise RemoteActionServiceError(status, "response exceeds the configured size limit")
        try:
            value = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_strict_json_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            raise RemoteActionServiceError(status, "response is not strict JSON") from exc
        if (
            type(value) is not dict
            or set(value) != {"receipt", "idempotent_replay"}
            or type(value.get("receipt")) is not dict
            or type(value.get("idempotent_replay")) is not bool
        ):
            raise RemoteActionServiceError(status, "response has an unsupported shape")
        return value


def make_observer_refund_tool(
    client: RemoteRefundActionClient,
    *,
    task_id: str,
    action_id: str,
    policy_id: str,
    policy_version: str,
    contract_sha256: str,
    tool_name: str = "refund_order",
):
    """Create a protected tool callable that can run only with observer context.

    The returned signature is designed for LocalPythonToolGateway registration.
    The caller/model supplies only business arguments. Task, action, policy,
    contract digest and principal identity remain in trusted worker/service
    configuration.
    """
    if not isinstance(client, RemoteRefundActionClient):
        raise TypeError("client must be a RemoteRefundActionClient")
    trusted = {
        "task_id": _safe_identifier(task_id, "task_id"),
        "action_id": _safe_identifier(action_id, "action_id"),
        "policy_id": _safe_identifier(policy_id, "policy_id"),
        "policy_version": _safe_identifier(policy_version, "policy_version"),
        "contract_sha256": contract_sha256,
        "tool_name": _safe_identifier(tool_name, "tool_name"),
    }
    if type(contract_sha256) is not str or _SHA256_RE.fullmatch(contract_sha256) is None:
        raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")

    def refund_order(
        resource_id: str,
        amount_minor: int,
        currency: str,
        expected_resource_version: int,
        *,
        observer_context: ObserverToolContext,
    ) -> dict[str, Any]:
        if observer_context.tool_name != trusted["tool_name"]:
            raise ValueError("observer context is bound to a different protected tool")
        execution = client.execute_refund(
            observer_context=observer_context,
            task_id=trusted["task_id"],
            action_id=trusted["action_id"],
            policy_id=trusted["policy_id"],
            policy_version=trusted["policy_version"],
            contract_sha256=trusted["contract_sha256"],
            resource_id=resource_id,
            amount_minor=amount_minor,
            currency=currency,
            expected_resource_version=expected_resource_version,
        )
        return {"refunded": True, "receipt": execution["receipt"]}

    refund_order.__name__ = trusted["tool_name"]
    refund_order.__qualname__ = trusted["tool_name"]
    return refund_order
