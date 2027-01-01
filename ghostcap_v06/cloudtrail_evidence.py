"""Positive-only AWS CloudTrail management-event observer.

The adapter verifies one configured management event for one resource/call.
CloudTrail Event History is regional, eventually consistent and limited to
management events retained for the last 90 days. Missing events are UNKNOWN.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .cloudtrail_anchor import (
    CloudTrailAnchorConflict,
    CloudTrailAnchorError,
    S3ObjectLockCloudTrailAnchor,
)
from .cloudtrail_store import (
    CloudTrailStoreError,
    canonical_sha256,
    cloudtrail_call_identity_sha256,
)
from .observer_protocol import AdapterCapabilities
from .provenance import create_effect_observer_receipt, create_run_finalization_receipt


MAX_CLOUDTRAIL_EVENT_BYTES = 1_048_576
MAX_LOOKUP_PAGES = 100
_MAX_ACCOUNT_ID = re.compile(r"^[0-9]{12}$")
_REGION = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-[0-9]$")
_RESOURCE_TOKEN = re.compile(r"^[A-Za-z0-9:/._+=,@-]{1,512}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class CloudTrailEvidenceError(RuntimeError):
    """CloudTrail evidence cannot support the configured positive-effect claim."""


@dataclass(frozen=True, slots=True)
class CloudTrailToolBinding:
    """Trusted configuration for one mutating tool and its expected AWS event.

    The binding is supplied by the observer operator, not by the agent. Only
    the resource identifier is extracted from the actual tool arguments.
    """

    tool: str
    event_source: str
    event_name: str
    resource_type: str
    resource_argument: str
    account_id: str
    region: str
    principal_arn: str
    resource_arn_argument: str | None = None
    raw_resource_type: str | None = None

    def __post_init__(self) -> None:
        for field in (
            "tool",
            "event_source",
            "event_name",
            "resource_type",
            "resource_argument",
            "principal_arn",
        ):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
        if not _MAX_ACCOUNT_ID.fullmatch(self.account_id):
            raise ValueError("account_id must be a 12-digit AWS account ID")
        if not _REGION.fullmatch(self.region):
            raise ValueError("region must be a supported AWS Region identifier")
        if not self.principal_arn.startswith("arn:"):
            raise ValueError("principal_arn must be an IAM principal ARN")
        if self.resource_arn_argument is not None and (
            not isinstance(self.resource_arn_argument, str) or not self.resource_arn_argument.strip()
        ):
            raise ValueError("resource_arn_argument must be non-empty when provided")
        if self.raw_resource_type is not None and (
            not isinstance(self.raw_resource_type, str) or not self.raw_resource_type.strip()
        ):
            raise ValueError("raw_resource_type must be non-empty when provided")


def _strict_json_object(raw: str, field: str) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw or len(raw.encode("utf-8")) > MAX_CLOUDTRAIL_EVENT_BYTES:
        raise CloudTrailEvidenceError(f"{field} must be a non-empty string within the size limit")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(
            raw,
            object_pairs_hook=unique_object,
            parse_constant=lambda item: (_ for _ in ()).throw(ValueError(f"invalid JSON constant: {item}")),
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise CloudTrailEvidenceError(f"{field} is not strict JSON") from exc
    if not isinstance(value, dict):
        raise CloudTrailEvidenceError(f"{field} must be a JSON object")
    return value


def _parse_time(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CloudTrailEvidenceError(f"{field} is not a valid ISO-8601 timestamp") from exc
    else:
        raise CloudTrailEvidenceError(f"{field} is missing or has an invalid type")
    if parsed.tzinfo is None:
        raise CloudTrailEvidenceError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _principal_arns(event: Mapping[str, Any]) -> set[str]:
    identity = event.get("userIdentity")
    if not isinstance(identity, Mapping):
        return set()
    found: set[str] = set()
    arn = identity.get("arn")
    if isinstance(arn, str):
        found.add(arn)
    session = identity.get("sessionContext")
    issuer = session.get("sessionIssuer") if isinstance(session, Mapping) else None
    issuer_arn = issuer.get("arn") if isinstance(issuer, Mapping) else None
    if isinstance(issuer_arn, str):
        found.add(issuer_arn)
    return found


class CloudTrailManagementEventObserverAdapter:
    """Durable positive-effect observer backed by a checkpoint store and S3.

    SQLite is suitable for a single host. DynamoDB conditional writes provide
    shared multi-host checkpoints and account/Region rate-slot reservations.
    An independent S3 Object Lock COMPLIANCE bucket reserves each
    (account, Region, EventId) and (account, Region, run_id, call_id) for the
    configured retention period.
    """

    def __init__(
        self,
        client: Any,
        *,
        tool_bindings: Mapping[str, CloudTrailToolBinding],
        store: Any,
        anchor: S3ObjectLockCloudTrailAnchor,
        observer_id: str,
        key_id: str,
        signer: Callable[[bytes], bytes],
        clock: Callable[[], datetime] | None = None,
        clock_skew_seconds: int = 5,
        max_pages: int = 100,
        page_delay_seconds: float = 0.5,
    ) -> None:
        if not callable(getattr(client, "lookup_events", None)):
            raise TypeError("client must expose the read-only lookup_events operation")
        required_store_methods = (
            "create_or_get_run",
            "has_run",
            "create_or_get_checkpoint",
            "get_checkpoint_for_call",
            "get_checkpoint",
            "prepare_anchor_claim",
            "complete_checkpoint",
            "lookup_rate_slot",
        )
        if any(not callable(getattr(store, method, None)) for method in required_store_methods):
            raise TypeError("store must implement the CloudTrail evidence checkpoint-store contract")
        if not isinstance(anchor, S3ObjectLockCloudTrailAnchor):
            raise TypeError("anchor must be an S3ObjectLockCloudTrailAnchor instance")
        if not isinstance(tool_bindings, Mapping) or not tool_bindings:
            raise ValueError("tool_bindings must be a non-empty mapping")
        if any(
            not isinstance(tool, str)
            or not isinstance(binding, CloudTrailToolBinding)
            or tool != binding.tool
            for tool, binding in tool_bindings.items()
        ):
            raise TypeError("each tool_bindings entry must map its exact tool name to a CloudTrailToolBinding")
        regions = {binding.region for binding in tool_bindings.values()}
        if len(regions) != 1:
            raise ValueError("one adapter instance may target exactly one AWS Region")
        client_region = getattr(getattr(client, "meta", None), "region_name", None)
        only_region = next(iter(regions))
        if client_region is not None and client_region != only_region:
            raise ValueError("CloudTrail client Region does not match the configured tool bindings")
        for name, value in (("observer_id", observer_id), ("key_id", key_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if not callable(signer):
            raise TypeError("signer must be callable")
        if not isinstance(clock_skew_seconds, int) or isinstance(clock_skew_seconds, bool) or not 0 <= clock_skew_seconds <= 300:
            raise ValueError("clock_skew_seconds must be between 0 and 300")
        if not isinstance(max_pages, int) or isinstance(max_pages, bool) or not 1 <= max_pages <= MAX_LOOKUP_PAGES:
            raise ValueError(f"max_pages must be between 1 and {MAX_LOOKUP_PAGES}")
        if not isinstance(page_delay_seconds, (int, float)) or isinstance(page_delay_seconds, bool) or not 0 <= page_delay_seconds <= 10:
            raise ValueError("page_delay_seconds must be between 0 and 10 seconds")

        self.client = client
        self.store = store
        self.anchor = anchor
        self.tool_bindings = dict(tool_bindings)
        self.observer_id = observer_id
        self.key_id = key_id
        self.signer = signer
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.clock_skew_seconds = clock_skew_seconds
        self.max_pages = max_pages
        self.page_delay_seconds = float(page_delay_seconds)
        self._lookup_lock = threading.Lock()


    @property
    def capabilities(self) -> AdapterCapabilities:
        scopes = tuple(
            f"aws.cloudtrail.management_event:{tool}"
            for tool in sorted(self.tool_bindings)
        )
        backend_id = getattr(self.store, "backend_id", "sqlite_wal")
        close_methods = (
            "list_run_checkpoints",
            "get_run_closure",
            "prepare_run_close",
            "complete_run_close",
        )
        supports_ledger_close = (
            getattr(self.store, "supports_atomic_run_close", False) is True
            and all(callable(getattr(self.store, method, None)) for method in close_methods)
        )
        if backend_id == "dynamodb_shared_control_plane":
            checkpoint_mode = "dynamodb_conditional_shared_checkpoint"
            rate_mode = "dynamodb_distributed_account_region_rate_reservation"
            consistency = "regional_event_history_plus_shared_dynamodb_checkpoint_and_external_worm_claim"
        else:
            checkpoint_mode = "sqlite_wal_durable_checkpoint"
            rate_mode = "sqlite_same_host_account_region_rate_lock"
            consistency = "regional_event_history_plus_durable_local_checkpoint_and_external_worm_claim"
        return AdapterCapabilities(
            adapter_id="aws.cloudtrail.management-event",
            adapter_version="0.3.0",
            source_kind="cloud_audit",
            source_system="AWS CloudTrail Event History",
            effect_scopes=scopes,
            evidence_modes=(
                "aws_cloudtrail_lookup_events",
                "regional_resource_name_filter",
                "paginated_management_event_record",
                checkpoint_mode,
                rate_mode,
                "s3_object_lock_compliance_event_claim",
                "s3_object_lock_compliance_call_claim",
                "s3_object_lock_compliance_run_closure_claim",
                "ed25519_observer_receipt",
                (
                    "dynamodb_single_item_atomic_observer_ledger_close"
                    if backend_id == "dynamodb_shared_control_plane" and supports_ledger_close
                    else "sqlite_atomic_observer_ledger_close"
                    if supports_ledger_close
                    else "observer_ledger_closure_unavailable"
                ),
                "ed25519_trace_bound_observer_ledger_close",
            ),
            consistency_model=consistency,
            supports_per_call_observation=True,
            supports_run_finalization=False,
            supports_observer_ledger_closure=supports_ledger_close,
            supports_negative_effect_assertions=False,
            supports_replay_protection=True,
            completeness_basis=(),
            limitations=(
                "positive evidence only: no matching event is UNKNOWN, never proof of absence",
                "Event History contains management events only; data events and Insights require other sources",
                "queries are limited to one AWS account and one AWS Region per lookup",
                "Event History retains only the past 90 days",
                "CloudTrail event delivery and visibility are eventually consistent",
                "one exact tool/action/resource/principal binding is required for each supported tool",
                "S3 Object Lock protects unique event and run/call claims only for the configured retention period",
                "DynamoDB shared checkpoints and rate reservations use client UTC clocks; keep observer hosts synchronized with NTP",
                "DynamoDB control-plane durability and rate coordination depend on the configured table, IAM policy, region and AWS availability",
                "the S3 bucket must have Object Lock and versioning enabled with a restrictive bucket policy",
                "a local SQLite rollback can lose local state, but cannot silently reuse an anchored event or run/call during retention",
                "observer-ledger closure is serialized by SQLite BEGIN IMMEDIATE or by a conditional DynamoDB META-item UpdateItem plus strongly consistent Query; it is not a CloudTrail source-side run watermark",
                "a closed observer ledger certifies only the registered CloudTrail-bound calls present in the sealed trace; it does not prove that all AWS effects or delayed events were captured",
                "the trace call manifest is derived from the supplied sealed trace; the verifier must independently check the close receipt against the same trace",
                "negative-effect assertions remain unsupported",
                "the signed GHOSTCAP receipt does not validate CloudTrail S3 log-file digest/signature chains",
            ),
        )

    def _now(self) -> datetime:
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise CloudTrailEvidenceError("observer clock must return a timezone-aware datetime")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _required_id(value: Any, field: str) -> str:
        if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
            raise CloudTrailEvidenceError(f"{field} must be a bounded identifier")
        return value

    def begin_run(self, *, run_id: str) -> dict[str, Any]:
        run_id = self._required_id(run_id, "run_id")
        try:
            already_open = self.store.create_or_get_run(run_id)
        except CloudTrailStoreError as exc:
            raise CloudTrailEvidenceError(str(exc)) from exc
        return {
            "run_id": run_id,
            "status": "active",
            "already_open": already_open,
            "observer_id": self.observer_id,
            "source": "AWS CloudTrail Event History",
            "durable": True,
            "external_claim_anchor": "s3_object_lock_compliance",
        }

    @staticmethod
    def _binding_record(binding: CloudTrailToolBinding) -> dict[str, Any]:
        return {
            "tool": binding.tool,
            "event_source": binding.event_source,
            "event_name": binding.event_name,
            "resource_type": binding.resource_type,
            "resource_argument": binding.resource_argument,
            "account_id": binding.account_id,
            "region": binding.region,
            "principal_arn": binding.principal_arn,
            "resource_arn_argument": binding.resource_arn_argument,
            "raw_resource_type": binding.raw_resource_type,
        }

    def begin_call(
        self,
        *,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        run_id = self._required_id(run_id, "run_id")
        call_id = self._required_id(call_id, "call_id")
        if not isinstance(arguments, dict):
            raise TypeError("arguments must be an object")
        binding = self.tool_bindings.get(tool)
        if binding is None:
            raise CloudTrailEvidenceError("tool is not registered in the trusted CloudTrail binding map")
        resource_name = arguments.get(binding.resource_argument)
        if not isinstance(resource_name, str) or not _RESOURCE_TOKEN.fullmatch(resource_name):
            raise CloudTrailEvidenceError("configured resource argument is missing or invalid")
        resource_arn = None
        if binding.resource_arn_argument is not None:
            resource_arn = arguments.get(binding.resource_arn_argument)
            if not isinstance(resource_arn, str) or not _RESOURCE_TOKEN.fullmatch(resource_arn):
                raise CloudTrailEvidenceError("configured resource ARN argument is missing or invalid")
        identity_sha256 = cloudtrail_call_identity_sha256(
            tool=tool,
            arguments=arguments,
            binding=self._binding_record(binding),
            resource_name=resource_name,
            resource_arn=resource_arn,
        )

        # Once a durable close intent exists, no tool invocation may be
        # started or replayed under this run ID. A run in "closing" without a
        # close record may still admit only its already-enrolled call IDs.
        closure_reader = getattr(self.store, "get_run_closure", None)
        if callable(closure_reader) and closure_reader(run_id) is not None:
            raise CloudTrailEvidenceError("run is closing or closed; new tool invocations are fenced")
        run_status_reader = getattr(self.store, "get_run_status", None)
        if callable(run_status_reader) and run_status_reader(run_id) == "closed":
            raise CloudTrailEvidenceError("run is closed; tool invocation is fenced")

        # Look up an existing checkpoint before requiring an active run. A
        # checkpoint admitted before the close fence must remain resumable
        # while the run is closing, but never after a durable close intent.
        try:
            existing = self.store.get_checkpoint_for_call(run_id, call_id)
        except CloudTrailStoreError as exc:
            raise CloudTrailEvidenceError(str(exc)) from exc
        if existing is not None:
            if existing["tool"] != tool or existing["arguments"] != arguments:
                raise CloudTrailEvidenceError("call ID already has a different durable CloudTrail checkpoint")
            if existing["binding"] != self._binding_record(binding):
                raise CloudTrailEvidenceError("call checkpoint belongs to a different trusted binding")
            return {
                "checkpoint_id": existing["checkpoint_id"],
                "state_before": existing["state_before"],
                "observer_id": self.observer_id,
                "already_completed": existing["status"] == "completed",
                "anchor_pending": existing["status"] == "anchoring",
            }

        if not self.store.has_run(run_id):
            # DynamoDB can have durably admitted this exact call ID but a
            # process may have crashed before its CALL# PutItem. Permit only
            # that previously admitted identity to complete checkpoint
            # persistence after the active->closing fence.
            admitted_lookup = getattr(self.store, "is_call_admitted", None)
            if (
                not callable(admitted_lookup)
                or not admitted_lookup(run_id, call_id, identity_sha256)
            ):
                raise CloudTrailEvidenceError(
                    "run has not been opened or this exact call identity was not admitted before closure"
                )

        started_at = self._now()
        query_start = started_at - timedelta(seconds=self.clock_skew_seconds)
        state_before = {
            "cloudtrail": {
                "query_start_time": query_start.isoformat(),
                "observer_started_at": started_at.isoformat(),
                "account_id": binding.account_id,
                "region": binding.region,
                "event_source": binding.event_source,
                "event_name": binding.event_name,
                "resource_type": binding.resource_type,
                "resource_name": resource_name,
                "resource_arn": resource_arn,
                "raw_resource_type": binding.raw_resource_type,
                "principal_arn": binding.principal_arn,
                "query_filter": {"AttributeKey": "ResourceName", "AttributeValue": resource_name},
            }
        }
        checkpoint_id = secrets.token_urlsafe(24)
        try:
            stored = self.store.create_or_get_checkpoint(
                checkpoint_id=checkpoint_id,
                run_id=run_id,
                call_id=call_id,
                tool=tool,
                arguments=arguments,
                binding=self._binding_record(binding),
                resource_name=resource_name,
                resource_arn=resource_arn,
                query_start_time=query_start.isoformat(),
                state_before=state_before,
            )
        except CloudTrailStoreError as exc:
            raise CloudTrailEvidenceError(str(exc)) from exc
        return {
            "checkpoint_id": stored["checkpoint_id"],
            "state_before": stored["state_before"],
            "observer_id": self.observer_id,
            "already_completed": stored["status"] == "completed",
            "anchor_pending": stored["status"] == "anchoring",
        }

    def _lookup_all(
        self,
        *,
        binding: CloudTrailToolBinding,
        resource_name: str,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        events_by_id: dict[str, dict[str, Any]] = {}
        next_token: str | None = None
        seen_tokens: set[str] = set()
        for page_number in range(self.max_pages):
            with self._lookup_lock:
                request: dict[str, Any] = {
                    "LookupAttributes": [
                        {"AttributeKey": "ResourceName", "AttributeValue": resource_name}
                    ],
                    "StartTime": start_time,
                    "EndTime": end_time,
                    "MaxResults": 50,
                }
                if next_token is not None:
                    request["NextToken"] = next_token
                try:
                    with self.store.lookup_rate_slot(
                        account_id=binding.account_id,
                        region=binding.region,
                        min_interval_seconds=self.page_delay_seconds,
                    ):
                        response = self.client.lookup_events(**request)
                except CloudTrailStoreError as exc:
                    raise CloudTrailEvidenceError(
                        "shared CloudTrail account/Region rate limiter failed"
                    ) from exc
                except Exception as exc:
                    raise CloudTrailEvidenceError("CloudTrail LookupEvents request failed") from exc
 
            if not isinstance(response, Mapping):
                raise CloudTrailEvidenceError("CloudTrail LookupEvents returned a non-object response")
            page_events = response.get("Events", [])
            if not isinstance(page_events, list):
                raise CloudTrailEvidenceError("CloudTrail LookupEvents Events field is malformed")
            for summary in page_events:
                if not isinstance(summary, Mapping):
                    raise CloudTrailEvidenceError("CloudTrail returned a malformed event summary")
                event_id = summary.get("EventId")
                if not isinstance(event_id, str) or not event_id:
                    raise CloudTrailEvidenceError("CloudTrail event summary omitted EventId")
                raw_event = summary.get("CloudTrailEvent")
                if not isinstance(raw_event, str):
                    raise CloudTrailEvidenceError("CloudTrail event summary omitted CloudTrailEvent")
                digest = hashlib.sha256(raw_event.encode("utf-8")).hexdigest()
                previous = events_by_id.get(event_id)
                if previous is not None and previous["digest"] != digest:
                    raise CloudTrailEvidenceError("CloudTrail returned conflicting records for one EventId")
                if previous is None:
                    events_by_id[event_id] = {
                        "summary": dict(summary),
                        "raw": raw_event,
                        "digest": digest,
                    }

            token = response.get("NextToken")
            if token in (None, ""):
                return list(events_by_id.values())
            if not isinstance(token, str):
                raise CloudTrailEvidenceError("CloudTrail returned a malformed NextToken")
            if token in seen_tokens or token == next_token:
                raise CloudTrailEvidenceError("CloudTrail pagination token repeated")
            seen_tokens.add(token)
            next_token = token

        raise CloudTrailEvidenceError("CloudTrail pagination exceeded the configured page limit")

    @staticmethod
    def _matches(
        record: dict[str, Any],
        *,
        binding: CloudTrailToolBinding,
        resource_name: str,
        resource_arn: str | None,
        expected_request_id: str,
        start_time: datetime,
        end_time: datetime,
    ) -> bool:
        summary = record["summary"]
        event = _strict_json_object(record["raw"], "CloudTrailEvent")

        if (
            summary.get("EventId") != event.get("eventID")
            or summary.get("EventName") != event.get("eventName")
            or summary.get("EventSource") != event.get("eventSource")
        ):
            return False
        if event.get("eventSource") != binding.event_source or event.get("eventName") != binding.event_name:
            return False
        if event.get("awsRegion") != binding.region or event.get("recipientAccountId") != binding.account_id:
            return False
        if event.get("requestID") != expected_request_id:
            return False
        read_only = event.get("readOnly")
        # Do not use tuple membership here: in Python, 0 == False, so a
        # malformed numeric value must not be accepted as a write event.
        if read_only is not False and read_only != "false":
            return False
        if event.get("errorCode") not in (None, "") or event.get("errorMessage") not in (None, ""):
            return False
        # CloudTrail eventCategory is required on current event records;
        # missing metadata must not be inferred to mean a management event.
        if event.get("eventCategory") != "Management":
            return False
        if binding.principal_arn not in _principal_arns(event):
            return False

        event_time = _parse_time(event.get("eventTime"), "CloudTrail eventTime")
        summary_time = _parse_time(summary.get("EventTime"), "CloudTrail EventTime")
        if event_time != summary_time or not start_time <= event_time <= end_time:
            return False

        resources = summary.get("Resources")
        if not isinstance(resources, list):
            return False
        if not any(
            isinstance(item, Mapping)
            and item.get("ResourceType") == binding.resource_type
            and item.get("ResourceName") == resource_name
            for item in resources
        ):
            return False
        raw_resources = event.get("resources")
        require_raw_resource_match = (
            binding.raw_resource_type is not None or resource_arn is not None
        )
        if require_raw_resource_match and not isinstance(raw_resources, list):
            return False
        if raw_resources is not None:
            if not isinstance(raw_resources, list):
                return False
            if require_raw_resource_match:
                if not any(
                    isinstance(item, Mapping)
                    and (
                        binding.raw_resource_type is None
                        or item.get("type") == binding.raw_resource_type
                    )
                    and (
                        resource_arn is None
                        or item.get("ARN") == resource_arn
                    )
                    for item in raw_resources
                ):
                    return False
        return True

    @staticmethod
    def _checkpoint_matches_anchor_record(checkpoint: Mapping[str, Any]) -> bool:
        """Bind mutable checkpoint columns/results back to the immutable S3 claim.

        The S3 object proves the exact anchor_record bytes. It does not, by
        itself, prove that separately stored SQLite/DynamoDB columns or the
        denormalized result JSON still describe that same record.
        """
        record = checkpoint.get("anchor_record")
        result = checkpoint.get("result")
        if not isinstance(record, Mapping) or not isinstance(result, dict):
            return False

        identity_fields = (
            "account_id",
            "region",
            "event_id",
            "event_sha256",
            "request_id",
            "run_id",
            "call_id",
            "tool",
            "call_event_sha256",
            "result_event_sha256",
        )
        if any(record.get(field) != checkpoint.get(field) for field in identity_fields):
            return False
        receipt = record.get("receipt")
        if (
            not isinstance(receipt, Mapping)
            or receipt != checkpoint.get("receipt")
            or result.get("receipt") != checkpoint.get("receipt")
            or receipt.get("run_id") != checkpoint.get("run_id")
            or receipt.get("call_id") != checkpoint.get("call_id")
            or receipt.get("tool") != checkpoint.get("tool")
        ):
            return False

        # The signed per-call receipt must describe the same event as both
        # the immutable claim and the mutable result snapshot. This also
        # prevents a corrupted pre-anchor checkpoint from rebinding a signed
        # receipt to a different event before the first S3 write.
        anchored_result = record.get("result")
        if not isinstance(anchored_result, Mapping):
            return False
        event = anchored_result.get("event")
        if not isinstance(event, Mapping) or any(
            event.get(event_field) != record.get(record_field)
            for event_field, record_field in (
                ("event_id", "event_id"),
                ("event_sha256", "event_sha256"),
                ("request_id", "request_id"),
                ("account_id", "account_id"),
                ("region", "region"),
            )
        ):
            return False
        effects = receipt.get("effects")
        if not isinstance(effects, list) or len(effects) != 1 or not isinstance(effects[0], Mapping):
            return False
        effect = effects[0]
        expected_effect = {
            "path": f"aws.cloudtrail.events.{record.get('event_id')}",
            "operation": event.get("event_name"),
            "resource_type": event.get("resource_type"),
            "resource_name": event.get("resource_name"),
            "event_id": record.get("event_id"),
            "event_time": event.get("event_time"),
            "request_id": record.get("request_id"),
            "event_sha256": record.get("event_sha256"),
        }
        if any(effect.get(field) != value for field, value in expected_effect.items()):
            return False

        # The immutable record is prepared before the S3 proof is attached to
        # the returned result. Strip only that later-added field and require
        # every other result field to match byte-for-byte at the JSON-value
        # level. This catches self-consistent edits to mutable event metadata.
        result_without_external_proof = dict(result)
        external_proof = result_without_external_proof.pop("external_anchor", None)
        if dict(anchored_result) != result_without_external_proof:
            return False

        if checkpoint.get("status") == "completed":
            return (
                isinstance(checkpoint.get("anchor_proof"), Mapping)
                and external_proof == checkpoint.get("anchor_proof")
            )
        if checkpoint.get("status") == "anchoring":
            return external_proof is None and checkpoint.get("anchor_proof") is None
        return False

    def _resume_anchor(self, checkpoint: dict[str, Any]) -> dict[str, Any]:
        """Retry an immutable two-key claim after a crash or transient S3 failure."""
        if not self._checkpoint_matches_anchor_record(checkpoint):
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "checkpoint_identity_differs_from_immutable_anchor",
                "receipt": None,
            }
        try:
            proof = self.anchor.claim(checkpoint["anchor_record"])
            result = dict(checkpoint["result"])
            result["external_anchor"] = proof
            completed = self.store.complete_checkpoint(
                checkpoint_id=checkpoint["checkpoint_id"],
                anchor_proof=proof,
                result=result,
            )
            return completed["result"]
        except (CloudTrailAnchorError, CloudTrailStoreError) as exc:
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "external_anchor_pending_or_conflicting",
                "checkpoint_status": "anchoring",
                "diagnostic": str(exc),
                "receipt": None,
            }

    def complete_call(
        self,
        *,
        checkpoint_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(checkpoint_id, str) or not checkpoint_id:
            raise CloudTrailEvidenceError("checkpoint_id is required")
        checkpoint = self.store.get_checkpoint(checkpoint_id)
        if checkpoint is None:
            raise CloudTrailEvidenceError("durable CloudTrail checkpoint does not exist")
        if not isinstance(call_event, dict) or not isinstance(result_event, dict):
            raise TypeError("call_event and result_event must be objects")
        if (
            call_event.get("call_id") != checkpoint["call_id"]
            or call_event.get("tool") != checkpoint["tool"]
            or call_event.get("arguments") != checkpoint["arguments"]
            or call_event.get("state_before") != checkpoint["state_before"]
        ):
            raise CloudTrailEvidenceError("call_event does not match the durable observer checkpoint")
        if type(result_event.get("ok")) is not bool or not isinstance(result_event.get("result"), dict):
            raise CloudTrailEvidenceError("result_event must preserve a boolean outcome and object result")

        try:
            call_digest = canonical_sha256(call_event)
            result_digest = canonical_sha256(result_event)
        except CloudTrailStoreError as exc:
            raise CloudTrailEvidenceError(str(exc)) from exc

        if checkpoint["status"] in ("anchoring", "completed"):
            if (
                checkpoint["call_event_sha256"] != call_digest
                or checkpoint["result_event_sha256"] != result_digest
            ):
                raise CloudTrailEvidenceError("CloudTrail call/result replay differs from its prepared evidence")
            if checkpoint["status"] == "anchoring":
                return self._resume_anchor(checkpoint)
            try:
                self.anchor.verify(checkpoint["anchor_record"], checkpoint["anchor_proof"])
            except CloudTrailAnchorError as exc:
                return {
                    "status": "unknown",
                    "effect_observed": None,
                    "reason": "external_anchor_verification_failed",
                    "diagnostic": str(exc),
                    "receipt": None,
                }
            if not self._checkpoint_matches_anchor_record(checkpoint):
                return {
                    "status": "unknown",
                    "effect_observed": None,
                    "reason": "checkpoint_identity_differs_from_immutable_anchor",
                    "receipt": None,
                }
            return copy.deepcopy(checkpoint["result"])

        if checkpoint["status"] != "pending":
            raise CloudTrailEvidenceError("durable observer checkpoint has an invalid status")

        tool_result = result_event["result"]
        response_metadata = tool_result.get("ResponseMetadata")
        aws_request_id = (
            response_metadata.get("RequestId")
            if isinstance(response_metadata, Mapping)
            else None
        )
        if not isinstance(aws_request_id, str) or not _IDENTIFIER.fullmatch(aws_request_id):
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "missing_aws_request_id_correlation",
                "receipt": None,
            }

        query_start = _parse_time(checkpoint["query_start_time"], "checkpoint query_start_time")
        completed_at = self._now()
        if completed_at < query_start:
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "observer_clock_regressed",
                "receipt": None,
            }

        try:
            records = self._lookup_all(
                binding=self.tool_bindings[checkpoint["tool"]],
                resource_name=checkpoint["resource_name"],
                start_time=query_start,
                end_time=completed_at,
            )
            binding = self.tool_bindings[checkpoint["tool"]]
            matches = [
                record
                for record in records
                if self._matches(
                    record,
                    binding=binding,
                    resource_name=checkpoint["resource_name"],
                    resource_arn=checkpoint["resource_arn"],
                    expected_request_id=aws_request_id,
                    start_time=query_start,
                    end_time=completed_at,
                )
            ]
        except CloudTrailEvidenceError as exc:
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "cloudtrail_lookup_incomplete",
                "diagnostic": str(exc),
                "receipt": None,
            }

        if not matches:
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "no_matching_cloudtrail_event_visible_yet",
                "pagination_complete": True,
                "receipt": None,
            }
        if len(matches) != 1:
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "multiple_matching_cloudtrail_events_are_ambiguous",
                "matching_event_count": len(matches),
                "pagination_complete": True,
                "receipt": None,
            }

        record = matches[0]
        event = _strict_json_object(record["raw"], "CloudTrailEvent")
        summary = record["summary"]
        event_time = _parse_time(event["eventTime"], "CloudTrail eventTime")
        state_after = {
            "cloudtrail": {
                "event_id": summary["EventId"],
                "event_time": event_time.isoformat(),
                "event_source": binding.event_source,
                "event_name": binding.event_name,
                "event_region": binding.region,
                "recipient_account_id": binding.account_id,
                "resource_type": binding.resource_type,
                "resource_name": checkpoint["resource_name"],
                "resource_arn": checkpoint["resource_arn"],
                "principal_arn": binding.principal_arn,
                "request_id": aws_request_id,
                "event_sha256": record["digest"],
                "pagination_complete": True,
                "query_completed_at": completed_at.isoformat(),
            }
        }
        scope = (
            f"account={binding.account_id};region={binding.region};"
            f"source={binding.event_source};event={binding.event_name};"
            f"resource={binding.resource_type}:{checkpoint['resource_name']}"
        )
        receipt = create_effect_observer_receipt(
            None,
            observer_id=self.observer_id,
            key_id=self.key_id,
            run_id=checkpoint["run_id"],
            call_event=call_event,
            result_event=result_event,
            effects=[{
                "path": f"aws.cloudtrail.events.{summary['EventId']}",
                "operation": binding.event_name,
                "resource_type": binding.resource_type,
                "resource_name": checkpoint["resource_name"],
                "event_id": summary["EventId"],
                "event_time": event_time.isoformat(),
                "request_id": aws_request_id,
                "event_sha256": record["digest"],
            }],
            coverage={
                "complete": True,
                "source": "AWS CloudTrail LookupEvents",
                "scope": scope,
                "pagination_complete": True,
                "query_start_time": query_start.isoformat(),
                "query_end_time": completed_at.isoformat(),
                "pages_fully_consumed": True,
                "assertion_kind": "positive_matching_management_event_only",
            },
            state_after=state_after,
            signer=self.signer,
        )
        result = {
            "status": "verified_effect",
            "effect_observed": True,
            "event": {
                "event_id": summary["EventId"],
                "event_source": binding.event_source,
                "event_name": binding.event_name,
                "event_time": event_time.isoformat(),
                "account_id": binding.account_id,
                "region": binding.region,
                "resource_type": binding.resource_type,
                "resource_name": checkpoint["resource_name"],
                "resource_arn": checkpoint["resource_arn"],
                "request_id": aws_request_id,
                "event_sha256": record["digest"],
            },
            "pagination_complete": True,
            "receipt": receipt,
        }
        anchor_record = {
            "account_id": binding.account_id,
            "region": binding.region,
            "event_id": summary["EventId"],
            "event_sha256": record["digest"],
            "request_id": aws_request_id,
            "run_id": checkpoint["run_id"],
            "call_id": checkpoint["call_id"],
            "tool": checkpoint["tool"],
            "call_event_sha256": call_digest,
            "result_event_sha256": result_digest,
            "receipt": receipt,
            "result": result,
        }
        try:
            prepared = self.store.prepare_anchor_claim(
                checkpoint_id=checkpoint_id,
                account_id=binding.account_id,
                region=binding.region,
                event_id=summary["EventId"],
                event_sha256=record["digest"],
                request_id=aws_request_id,
                call_event_sha256=call_digest,
                result_event_sha256=result_digest,
                anchor_record=anchor_record,
                receipt=receipt,
                result=result,
            )
        except CloudTrailStoreError as exc:
            return {
                "status": "unknown",
                "effect_observed": None,
                "reason": "local_event_claim_conflict",
                "diagnostic": str(exc),
                "receipt": None,
            }
        return self._resume_anchor(prepared)

    def finalize_run(
        self,
        *,
        run_id: str,
        trace_sha256: str,
        trace: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Close the registered observer call ledger, not the AWS event stream.

        When the sealed trace is supplied, its canonical digest is checked and
        its CloudTrail-bound tool calls are reconciled one-to-one with completed
        positive-event checkpoints. A SQLite transaction then fences new calls;
        a third S3 Object Lock claim anchors the signed close receipt.

        This is intentionally named an observer-ledger close: CloudTrail has no
        per-agent-run source-side watermark, so source-event completeness and
        negative-effect assertions remain unsupported.
        """
        run_id = self._required_id(run_id, "run_id")
        if not isinstance(trace_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", trace_sha256):
            raise CloudTrailEvidenceError("trace_sha256 must be a lowercase SHA-256 digest")

        close_methods = (
            "list_run_checkpoints",
            "get_run_closure",
            "prepare_run_close",
            "complete_run_close",
        )
        if (
            getattr(self.store, "supports_atomic_run_close", False) is not True
            or any(not callable(getattr(self.store, method, None)) for method in close_methods)
        ):
            return {
                "status": "unknown",
                "run_id": run_id,
                "reason": "store_does_not_support_atomic_observer_ledger_closure",
                "source_event_completeness": "not_established",
                "negative_effect_assertions_supported": False,
                "receipt": None,
            }
        if trace is None:
            return {
                "status": "unknown",
                "run_id": run_id,
                "reason": "sealed_trace_required_for_observer_ledger_closure",
                "source_event_completeness": "not_established",
                "negative_effect_assertions_supported": False,
                "receipt": None,
            }
        if not isinstance(trace, list) or any(not isinstance(item, dict) for item in trace):
            raise TypeError("trace must be a list of trace-event objects")

        try:
            observed_trace_sha256 = canonical_sha256(trace)
        except CloudTrailStoreError as exc:
            raise CloudTrailEvidenceError(str(exc)) from exc
        if observed_trace_sha256 != trace_sha256:
            return {
                "status": "unknown",
                "run_id": run_id,
                "reason": "sealed_trace_digest_mismatch",
                "source_event_completeness": "not_established",
                "negative_effect_assertions_supported": False,
                "receipt": None,
            }

        existing_closure = self.store.get_run_closure(run_id)
        run_status_reader = getattr(self.store, "get_run_status", None)
        run_status = run_status_reader(run_id) if callable(run_status_reader) else None
        if (
            existing_closure is None
            and not self.store.has_run(run_id)
            and run_status != "closing"
        ):
            raise CloudTrailEvidenceError("run has not been opened or is already closed")

        trace_calls: dict[str, dict[str, Any]] = {}
        trace_results: dict[str, list[dict[str, Any]]] = {}
        for item in trace:
            kind = item.get("kind")
            if kind == "tool_call":
                tool_name = item.get("tool")
                if not isinstance(tool_name, str) or not tool_name:
                    return {
                        "status": "unknown",
                        "run_id": run_id,
                        "reason": "trace_has_malformed_tool_name",
                        "receipt": None,
                        "source_event_completeness": "not_established",
                        "negative_effect_assertions_supported": False,
                    }
                if tool_name not in self.tool_bindings:
                    continue
                call_id = item.get("call_id")
                if not isinstance(call_id, str) or not _IDENTIFIER.fullmatch(call_id):
                    return {
                        "status": "unknown",
                        "run_id": run_id,
                        "reason": "trace_has_malformed_cloudtrail_call_id",
                        "receipt": None,
                        "source_event_completeness": "not_established",
                        "negative_effect_assertions_supported": False,
                    }
                if call_id in trace_calls:
                    return {
                        "status": "unknown",
                        "run_id": run_id,
                        "reason": "trace_has_duplicate_cloudtrail_tool_call",
                        "call_id": call_id,
                        "receipt": None,
                        "source_event_completeness": "not_established",
                        "negative_effect_assertions_supported": False,
                    }
                if not isinstance(item.get("arguments"), dict) or not isinstance(item.get("state_before"), dict):
                    return {
                        "status": "unknown",
                        "run_id": run_id,
                        "reason": "trace_cloudtrail_call_missing_arguments_or_observer_checkpoint",
                        "call_id": call_id,
                        "receipt": None,
                        "source_event_completeness": "not_established",
                        "negative_effect_assertions_supported": False,
                    }
                trace_calls[call_id] = {
                    "call_event": {
                        "call_id": call_id,
                        "tool": item["tool"],
                        "arguments": item["arguments"],
                        "state_before": item["state_before"],
                    },
                    "tool": tool_name,
                }
            elif kind == "tool_result":
                call_id = item.get("call_id")
                if isinstance(call_id, str):
                    trace_results.setdefault(call_id, []).append(item)

        checkpoints = self.store.list_run_checkpoints(run_id)
        checkpoint_by_call = {item["call_id"]: item for item in checkpoints}
        manifest: list[dict[str, Any]] = []
        for call_id, captured in trace_calls.items():
            results = trace_results.get(call_id, [])
            if len(results) != 1:
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "trace_cloudtrail_call_has_missing_or_duplicate_result",
                    "call_id": call_id,
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            result_event_raw = results[0]
            if type(result_event_raw.get("ok")) is not bool or not isinstance(result_event_raw.get("result"), dict):
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "trace_cloudtrail_tool_result_is_malformed",
                    "call_id": call_id,
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            result_event = {
                "ok": result_event_raw["ok"],
                "result": result_event_raw["result"],
            }
            try:
                call_hash = canonical_sha256(captured["call_event"])
                result_hash = canonical_sha256(result_event)
            except CloudTrailStoreError as exc:
                raise CloudTrailEvidenceError(str(exc)) from exc

            checkpoint = checkpoint_by_call.get(call_id)
            if checkpoint is None:
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "trace_contains_cloudtrail_call_without_observer_checkpoint",
                    "call_id": call_id,
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            if checkpoint["status"] != "completed":
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "run_contains_pending_or_anchoring_cloudtrail_checkpoint",
                    "call_id": call_id,
                    "checkpoint_status": checkpoint["status"],
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            if (
                checkpoint["tool"] != captured["tool"]
                or checkpoint["arguments"] != captured["call_event"]["arguments"]
                or checkpoint["state_before"] != captured["call_event"]["state_before"]
                or checkpoint["call_event_sha256"] != call_hash
                or checkpoint["result_event_sha256"] != result_hash
            ):
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "sealed_trace_call_result_differs_from_observer_checkpoint",
                    "call_id": call_id,
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            manifest.append({
                "call_id": call_id,
                "tool": captured["tool"],
                "call_event_sha256": call_hash,
                "result_event_sha256": result_hash,
            })

        if set(checkpoint_by_call) != set(trace_calls):
            return {
                "status": "unknown",
                "run_id": run_id,
                "reason": "observer_checkpoint_set_does_not_match_sealed_trace",
                "trace_call_count": len(trace_calls),
                "checkpoint_count": len(checkpoints),
                "receipt": None,
                "source_event_completeness": "not_established",
                "negative_effect_assertions_supported": False,
            }

        manifest.sort(key=lambda item: item["call_id"])
        try:
            manifest_sha256 = canonical_sha256(manifest)
        except CloudTrailStoreError as exc:
            raise CloudTrailEvidenceError(str(exc)) from exc

        call_summaries: list[dict[str, Any]] = []
        for checkpoint in checkpoints:
            if checkpoint["status"] != "completed":
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "run_contains_pending_or_anchoring_cloudtrail_checkpoint",
                    "call_id": checkpoint["call_id"],
                    "checkpoint_status": checkpoint["status"],
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            if (
                not isinstance(checkpoint.get("result"), dict)
                or checkpoint["result"].get("status") != "verified_effect"
                or checkpoint["result"].get("effect_observed") is not True
                or not isinstance(checkpoint.get("anchor_record"), dict)
                or not isinstance(checkpoint.get("anchor_proof"), dict)
                or checkpoint.get("receipt") != checkpoint["anchor_record"].get("receipt")
                or checkpoint.get("receipt") != checkpoint["result"].get("receipt")
                or checkpoint["result"].get("external_anchor") != checkpoint.get("anchor_proof")
            ):
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "completed_checkpoint_lacks_positive_effect_or_external_claim",
                    "call_id": checkpoint["call_id"],
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            try:
                self.anchor.verify(checkpoint["anchor_record"], checkpoint["anchor_proof"])
            except CloudTrailAnchorError as exc:
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "per_call_external_anchor_reverification_failed",
                    "call_id": checkpoint["call_id"],
                    "diagnostic": str(exc),
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            if not self._checkpoint_matches_anchor_record(checkpoint):
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "checkpoint_identity_differs_from_immutable_anchor",
                    "call_id": checkpoint["call_id"],
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            event = checkpoint["result"].get("event", {})
            if (
                event.get("event_id") != checkpoint["event_id"]
                or event.get("event_sha256") != checkpoint["event_sha256"]
                or event.get("request_id") != checkpoint["request_id"]
                or event.get("account_id") != checkpoint["account_id"]
                or event.get("region") != checkpoint["region"]
            ):
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "completed_checkpoint_result_identity_mismatch",
                    "call_id": checkpoint["call_id"],
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            call_summaries.append({
                "call_id": checkpoint["call_id"],
                "tool": checkpoint["tool"],
                "account_id": checkpoint["account_id"],
                "region": checkpoint["region"],
                "event_id": checkpoint["event_id"],
                "event_sha256": checkpoint["event_sha256"],
                "request_id": checkpoint["request_id"],
                "call_event_sha256": checkpoint["call_event_sha256"],
                "result_event_sha256": checkpoint["result_event_sha256"],
                "anchor_claim_sha256": checkpoint["anchor_proof"].get("claim_sha256"),
                "event_source": event.get("event_source"),
                "event_name": event.get("event_name"),
            })

        if existing_closure is not None:
            if (
                existing_closure["trace_sha256"] != trace_sha256
                or existing_closure["trace_call_manifest_sha256"] != manifest_sha256
            ):
                return {
                    "status": "unknown",
                    "run_id": run_id,
                    "reason": "run_already_closed_against_different_trace_or_call_manifest",
                    "receipt": None,
                    "source_event_completeness": "not_established",
                    "negative_effect_assertions_supported": False,
                }
            closure = existing_closure
        else:
            state_snapshot = {
                "cloudtrail_run": {
                    "run_id": run_id,
                    "trace_sha256": trace_sha256,
                    "trace_call_manifest_sha256": manifest_sha256,
                    "registered_tool_names": sorted(self.tool_bindings),
                    "registered_call_count": len(call_summaries),
                    "calls": sorted(call_summaries, key=lambda item: item["call_id"]),
                    "closure_kind": "observer_ledger_only",
                }
            }
            scope = (
                "positive CloudTrail management-event claims for the exact "
                "registered tool-call set in the sealed trace; no assertion "
                "about other AWS activity or event absence"
            )
            coverage = {
                "complete": True,
                "source": "GHOSTCAP durable SQLite CloudTrail observer checkpoint ledger",
                "scope": scope,
                "state_path": "cloudtrail_run",
                "assertion_kind": "observer_ledger_closure_only",
                "completeness_semantics": "complete only for the registered CloudTrail-bound calls present in the supplied sealed trace",
                "trace_digest_verified_by_observer": True,
                "trace_call_manifest_sha256": manifest_sha256,
                "registered_call_count": len(call_summaries),
                "all_registered_calls_completed": True,
                "all_per_call_immutable_claims_reverified": True,
                "cloudtrail_event_completeness": "not_established",
                "source_side_run_watermark": "unavailable",
                "negative_effect_assertions_supported": False,
            }
            receipt = create_run_finalization_receipt(
                None,
                observer_id=self.observer_id,
                key_id=self.key_id,
                run_id=run_id,
                trace_sha256_value=trace_sha256,
                state_snapshot=state_snapshot,
                coverage=coverage,
                finalized_at=self._now().isoformat(),
                signer=self.signer,
            )
            anchor_record = {
                "run_id": run_id,
                "trace_sha256": trace_sha256,
                "trace_call_manifest_sha256": manifest_sha256,
                "observer_id": self.observer_id,
                "key_id": self.key_id,
                "state_snapshot": state_snapshot,
                "receipt": receipt,
            }
            try:
                closure = self.store.prepare_run_close(
                    run_id=run_id,
                    trace_sha256=trace_sha256,
                    trace_call_manifest_sha256=manifest_sha256,
                    expected_checkpoint_ids=sorted(item["checkpoint_id"] for item in checkpoints),
                    state_snapshot=state_snapshot,
                    receipt=receipt,
                    anchor_record=anchor_record,
                )
            except CloudTrailStoreError as exc:
                # Another finalizer may have won with a slightly different
                # receipt timestamp. Reuse its durable record only when the
                # trace and exact normalized call manifest match.
                winner = self.store.get_run_closure(run_id)
                if (
                    winner is None
                    or winner["trace_sha256"] != trace_sha256
                    or winner["trace_call_manifest_sha256"] != manifest_sha256
                ):
                    return {
                        "status": "unknown",
                        "run_id": run_id,
                        "reason": "atomic_observer_ledger_close_preparation_failed",
                        "diagnostic": str(exc),
                        "receipt": None,
                        "source_event_completeness": "not_established",
                        "negative_effect_assertions_supported": False,
                    }
                closure = winner

        try:
            proof = self.anchor.claim_run_finalization(closure["anchor_record"])
            closed = self.store.complete_run_close(run_id=run_id, anchor_proof=proof)
            self.anchor.verify_run_finalization(closed["anchor_record"], proof)
        except (CloudTrailAnchorError, CloudTrailStoreError) as exc:
            return {
                "status": "unknown",
                "run_id": run_id,
                "reason": "observer_ledger_close_anchor_pending_or_conflicting",
                "checkpoint_status": "anchoring",
                "diagnostic": str(exc),
                "receipt": None,
                "source_event_completeness": "not_established",
                "negative_effect_assertions_supported": False,
            }

        return {
            "status": "observer_ledger_closed",
            "run_id": run_id,
            "trace_sha256": trace_sha256,
            "trace_call_manifest_sha256": manifest_sha256,
            "registered_call_count": len(manifest),
            "receipt": closed["receipt"],
            "state_snapshot": closed["state_snapshot"],
            "external_anchor": closed["anchor_proof"],
            "source_event_completeness": "not_established",
            "negative_effect_assertions_supported": False,
            "assurance_boundary": "observer-ledger closure only; not a CloudTrail source-side completeness or negative-effect proof",
        }
