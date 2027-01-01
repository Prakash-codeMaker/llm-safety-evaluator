"""Shared CloudTrail evidence control plane backed by DynamoDB.

This backend implements the same checkpoint-store surface as
SQLiteCloudTrailEvidenceStore, but coordinates multiple hosts through
DynamoDB conditional writes. It intentionally does not provision resources;
see infra/cloudtrail-anchor for the table and IAM policy.

The rate limiter uses client-supplied UTC timestamps in conditional updates.
All observer hosts must have synchronized clocks (for example, chrony/NTP)
and should use a conservative interval. It is a distributed reservation
mechanism, not a provider-side quota guarantee.
"""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator, Mapping

from .cloudtrail_store import CloudTrailStoreError, canonical_json


_ACCOUNT_ID = re.compile(r"^[0-9]{12}$")
_REGION = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-[0-9]$")
_REQUIRED_TABLE_METHODS = ("get_item", "put_item", "update_item", "scan")
_CLAIM_IDENTITY_FIELDS = (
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


def _same_anchor_claim_identity(left: Any, right: Any) -> bool:
    """Compare effect and signer identity while excluding worker-local receipt time."""
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False
    if not all(left.get(field) == right.get(field) for field in _CLAIM_IDENTITY_FIELDS):
        return False
    left_receipt = left.get("receipt")
    right_receipt = right.get("receipt")
    if not isinstance(left_receipt, Mapping) or not isinstance(right_receipt, Mapping):
        return False
    signer_fields = (
        "scheme",
        "observer_id",
        "key_id",
        "run_id",
        "call_id",
        "tool",
        "arguments_sha256",
        "result_sha256",
        "state_before_sha256",
    )
    if not all(left_receipt.get(field) == right_receipt.get(field) for field in signer_fields):
        return False
    left_coverage = left_receipt.get("coverage")
    right_coverage = right_receipt.get("coverage")
    if not isinstance(left_coverage, Mapping) or not isinstance(right_coverage, Mapping):
        return left_coverage == right_coverage
    coverage_fields = (
        "complete",
        "source",
        "scope",
        "pagination_complete",
        "pages_fully_consumed",
        "query_start_time",
        "assertion_kind",
    )
    return (
        left_receipt.get("effects") == right_receipt.get("effects")
        and all(
            left_coverage.get(field) == right_coverage.get(field)
            for field in coverage_fields
        )
    )


def _is_conditional_failure(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if isinstance(response, Mapping):
        error = response.get("Error")
        if isinstance(error, Mapping):
            return error.get("Code") == "ConditionalCheckFailedException"
    return exc.__class__.__name__ in {
        "ConditionalCheckFailedException",
        "ConditionalCheckFailed",
    }


def _parse_json(value: Any, field: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise CloudTrailStoreError(f"DynamoDB checkpoint has malformed {field}") from exc
    if not isinstance(parsed, dict):
        raise CloudTrailStoreError(f"DynamoDB checkpoint {field} must be a JSON object")
    return parsed


class DynamoDBCloudTrailEvidenceStore:
    """Multi-host CloudTrail run/checkpoint store using DynamoDB conditions.

    Required table key schema:
      * partition key: PK (String)
      * sort key: SK (String)

    Every write that reserves a run, call, event, or rate-limit slot is
    conditional and therefore serialized by DynamoDB across hosts. The S3
    Object Lock anchor remains the independent immutable evidence boundary.
    """

    backend_id = "dynamodb_shared_control_plane"

    def __init__(
        self,
        table: Any,
        *,
        rate_limit_wait_seconds: float = 15.0,
        rate_limit_clock_skew_margin_seconds: float = 0.1,
        clock: Any = None,
        sleep: Any = None,
    ) -> None:
        if any(not callable(getattr(table, name, None)) for name in _REQUIRED_TABLE_METHODS):
            raise TypeError("table must be a boto3 DynamoDB Table resource")
        if (
            not isinstance(rate_limit_wait_seconds, (int, float))
            or isinstance(rate_limit_wait_seconds, bool)
            or not 1 <= rate_limit_wait_seconds <= 120
        ):
            raise ValueError("rate_limit_wait_seconds must be between 1 and 120 seconds")
        if (
            not isinstance(rate_limit_clock_skew_margin_seconds, (int, float))
            or isinstance(rate_limit_clock_skew_margin_seconds, bool)
            or not 0 <= rate_limit_clock_skew_margin_seconds <= 2
        ):
            raise ValueError("rate_limit_clock_skew_margin_seconds must be between 0 and 2 seconds")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable")
        if sleep is not None and not callable(sleep):
            raise TypeError("sleep must be callable")
        self.table = table
        self.rate_limit_wait_seconds = float(rate_limit_wait_seconds)
        self.rate_limit_clock_skew_margin_seconds = float(rate_limit_clock_skew_margin_seconds)
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep

    @staticmethod
    def _run_key(run_id: str) -> dict[str, str]:
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 256:
            raise ValueError("run_id must be a non-empty identifier of at most 256 characters")
        return {"PK": f"RUN#{run_id}", "SK": "META"}

    @staticmethod
    def _call_key(run_id: str, call_id: str) -> dict[str, str]:
        if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 256:
            raise ValueError("call_id must be a non-empty identifier of at most 256 characters")
        return {"PK": f"RUN#{run_id}", "SK": f"CALL#{call_id}"}

    @staticmethod
    def _checkpoint_key(checkpoint_id: str) -> dict[str, str]:
        if not isinstance(checkpoint_id, str) or not checkpoint_id.strip() or len(checkpoint_id) > 256:
            raise ValueError("checkpoint_id must be a non-empty identifier of at most 256 characters")
        return {"PK": f"CHECKPOINT#{checkpoint_id}", "SK": "LOOKUP"}

    @staticmethod
    def _event_key(account_id: str, region: str, event_id: str) -> dict[str, str]:
        if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
            raise ValueError("account_id must be a 12-digit AWS account ID")
        if not isinstance(region, str) or not _REGION.fullmatch(region):
            raise ValueError("region must be a valid AWS Region identifier")
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 512:
            raise ValueError("event_id must be a non-empty identifier of at most 512 characters")
        return {"PK": f"EVENT#{account_id}#{region}#{event_id}", "SK": "CLAIM"}

    def _get(self, key: Mapping[str, str]) -> dict[str, Any] | None:
        try:
            response = self.table.get_item(Key=dict(key), ConsistentRead=True)
        except Exception as exc:
            raise CloudTrailStoreError("DynamoDB checkpoint read failed") from exc
        item = response.get("Item") if isinstance(response, Mapping) else None
        return dict(item) if isinstance(item, Mapping) else None

    @staticmethod
    def _checkpoint_row(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if item is None:
            return None
        return {
            "checkpoint_id": item.get("checkpoint_id"),
            "run_id": item.get("run_id"),
            "call_id": item.get("call_id"),
            "tool": item.get("tool"),
            "arguments": _parse_json(item.get("arguments_json"), "arguments_json"),
            "binding": _parse_json(item.get("binding_json"), "binding_json"),
            "resource_name": item.get("resource_name"),
            "resource_arn": item.get("resource_arn"),
            "query_start_time": item.get("query_start_time"),
            "state_before": _parse_json(item.get("state_before_json"), "state_before_json"),
            "status": item.get("status"),
            "account_id": item.get("account_id"),
            "region": item.get("region"),
            "event_id": item.get("event_id"),
            "event_sha256": item.get("event_sha256"),
            "request_id": item.get("request_id"),
            "call_event_sha256": item.get("call_event_sha256"),
            "result_event_sha256": item.get("result_event_sha256"),
            "anchor_record": (
                _parse_json(item.get("anchor_record_json"), "anchor_record_json")
                if item.get("anchor_record_json") is not None else None
            ),
            "receipt": (
                _parse_json(item.get("receipt_json"), "receipt_json")
                if item.get("receipt_json") is not None else None
            ),
            "result": (
                _parse_json(item.get("result_json"), "result_json")
                if item.get("result_json") is not None else None
            ),
            "anchor_proof": (
                _parse_json(item.get("anchor_proof_json"), "anchor_proof_json")
                if item.get("anchor_proof_json") is not None else None
            ),
        }

    def create_or_get_run(self, run_id: str) -> bool:
        key = self._run_key(run_id)
        try:
            self.table.put_item(
                Item={**key, "run_id": run_id, "status": "active"},
                ConditionExpression="attribute_not_exists(PK)",
            )
            return False
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB run creation failed") from exc
        existing = self._get(key)
        if existing is None or existing.get("status") != "active":
            raise CloudTrailStoreError("CloudTrail run exists but is not active")
        return True

    def has_run(self, run_id: str) -> bool:
        item = self._get(self._run_key(run_id))
        return item is not None and item.get("status") == "active"

    def get_checkpoint_for_call(self, run_id: str, call_id: str) -> dict[str, Any] | None:
        item = self._get(self._call_key(run_id, call_id))
        return self._checkpoint_row(item)

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        pointer = self._get(self._checkpoint_key(checkpoint_id))
        if pointer is None:
            return None
        item = self._get(self._call_key(pointer["run_id"], pointer["call_id"]))
        if item is None or item.get("checkpoint_id") != checkpoint_id:
            return None
        return self._checkpoint_row(item)

    def _ensure_checkpoint_pointer(self, checkpoint: Mapping[str, Any]) -> None:
        key = self._checkpoint_key(checkpoint["checkpoint_id"])
        pointer = {
            **key,
            "checkpoint_id": checkpoint["checkpoint_id"],
            "run_id": checkpoint["run_id"],
            "call_id": checkpoint["call_id"],
        }
        try:
            self.table.put_item(
                Item=pointer,
                ConditionExpression="attribute_not_exists(PK)",
            )
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB checkpoint lookup registration failed") from exc
            existing = self._get(key)
            if existing is None or (
                existing.get("run_id") != checkpoint["run_id"]
                or existing.get("call_id") != checkpoint["call_id"]
            ):
                raise CloudTrailStoreError("checkpoint ID is already mapped to a different call") from exc

    def create_or_get_checkpoint(
        self,
        *,
        checkpoint_id: str,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        binding: dict[str, Any],
        resource_name: str,
        resource_arn: str | None,
        query_start_time: str,
        state_before: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.has_run(run_id):
            raise CloudTrailStoreError("CloudTrail run has not been opened")
        call_key = self._call_key(run_id, call_id)
        arguments_json = canonical_json(arguments)
        binding_json = canonical_json(binding)
        checkpoint = {
            **call_key,
            "checkpoint_id": checkpoint_id,
            "run_id": run_id,
            "call_id": call_id,
            "tool": tool,
            "arguments_json": arguments_json,
            "binding_json": binding_json,
            "resource_name": resource_name,
            "resource_arn": resource_arn,
            "query_start_time": query_start_time,
            "state_before_json": canonical_json(state_before),
            "status": "pending",
        }
        try:
            self.table.put_item(
                Item=checkpoint,
                ConditionExpression="attribute_not_exists(PK)",
            )
            stored = checkpoint
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB call checkpoint creation failed") from exc
            stored = self._get(call_key)
            if stored is None or (
                stored.get("tool") != tool
                or stored.get("arguments_json") != arguments_json
                or stored.get("binding_json") != binding_json
            ):
                raise CloudTrailStoreError(
                    "call ID already has a different durable CloudTrail checkpoint"
                ) from exc
        self._ensure_checkpoint_pointer(stored)
        row = self._checkpoint_row(stored)
        if row is None:
            raise CloudTrailStoreError("DynamoDB checkpoint could not be read back")
        return row

    def prepare_anchor_claim(
        self,
        *,
        checkpoint_id: str,
        account_id: str,
        region: str,
        event_id: str,
        event_sha256: str,
        request_id: str,
        call_event_sha256: str,
        result_event_sha256: str,
        anchor_record: dict[str, Any],
        receipt: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        checkpoint = self.get_checkpoint(checkpoint_id)
        if checkpoint is None:
            raise CloudTrailStoreError("durable CloudTrail checkpoint does not exist")

        identity = {
            "account_id": account_id,
            "region": region,
            "event_id": event_id,
            "event_sha256": event_sha256,
            "request_id": request_id,
            "run_id": checkpoint["run_id"],
            "call_id": checkpoint["call_id"],
            "tool": checkpoint["tool"],
            "call_event_sha256": call_event_sha256,
            "result_event_sha256": result_event_sha256,
        }
        if any(anchor_record.get(field) != value for field, value in identity.items()):
            raise CloudTrailStoreError(
                "anchor record identity does not match its durable checkpoint"
            )
        if anchor_record.get("receipt") != receipt or anchor_record.get("result") != result:
            raise CloudTrailStoreError(
                "anchor record receipt/result does not match its prepared values"
            )

        identity_fields = {
            key: value
            for key, value in identity.items()
            if key not in ("run_id", "call_id", "tool")
        }
        if checkpoint["status"] in ("anchoring", "completed"):
            # The first worker that persists an anchor intent is canonical.
            # Other workers may have observed the same effect at slightly
            # different times and therefore constructed different signed
            # receipt timestamps. Reuse the winner only when all immutable
            # event/call/result identity fields match.
            if not all(checkpoint.get(key) == value for key, value in identity_fields.items()):
                raise CloudTrailStoreError(
                    "CloudTrail checkpoint replay differs from its prepared anchor claim"
                )
            if not _same_anchor_claim_identity(checkpoint.get("anchor_record"), anchor_record):
                raise CloudTrailStoreError(
                    "CloudTrail checkpoint replay differs from its prepared anchor claim"
                )
            return checkpoint
        if checkpoint["status"] != "pending":
            raise CloudTrailStoreError("CloudTrail checkpoint is not pending")

        event_key = self._event_key(account_id, region, event_id)
        anchor_json = canonical_json(anchor_record)
        event_claim = {
            **event_key,
            "account_id": account_id,
            "region": region,
            "event_id": event_id,
            "event_sha256": event_sha256,
            "anchor_record_json": anchor_json,
        }

        # Reserve the event identity first. If a process crashes after this
        # put, an identical-core retry adopts the first stored record, even if
        # its local query completion timestamp/receipt differs slightly.
        try:
            self.table.put_item(
                Item=event_claim,
                ConditionExpression="attribute_not_exists(PK)",
            )
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB event claim reservation failed") from exc
            existing = self._get(event_key)
            if existing is None or existing.get("event_sha256") != event_sha256:
                raise CloudTrailStoreError(
                    "CloudTrail event is already reserved by a different call or evidence record"
                ) from exc
            existing_json = existing.get("anchor_record_json")
            existing_record = _parse_json(existing_json, "anchor_record_json")
            if not _same_anchor_claim_identity(existing_record, anchor_record):
                raise CloudTrailStoreError(
                    "CloudTrail event is already reserved by a different call or evidence record"
                ) from exc
            existing_receipt = existing_record.get("receipt")
            existing_result = existing_record.get("result")
            if not isinstance(existing_receipt, dict) or not isinstance(existing_result, dict):
                raise CloudTrailStoreError(
                    "DynamoDB event claim contains an incomplete prepared anchor record"
                ) from exc
            # The event reservation is the first durable winner. Use its
            # exact record, receipt and result for the call checkpoint.
            anchor_record = existing_record
            anchor_json = existing_json
            receipt = existing_receipt
            result = existing_result

        receipt_json = canonical_json(receipt)
        result_json = canonical_json(result)
        fields = {
            **identity_fields,
            "anchor_record_json": anchor_json,
            "receipt_json": receipt_json,
            "result_json": result_json,
        }
        try:
            self.table.update_item(
                Key=self._call_key(checkpoint["run_id"], checkpoint["call_id"]),
                UpdateExpression=(
                    "SET #status = :anchoring, account_id = :account, #region = :region, "
                    "event_id = :event, event_sha256 = :event_hash, request_id = :request, "
                    "call_event_sha256 = :call_hash, result_event_sha256 = :result_hash, "
                    "anchor_record_json = :anchor, receipt_json = :receipt, result_json = :result"
                ),
                ConditionExpression="#status = :pending",
                ExpressionAttributeNames={"#status": "status", "#region": "region"},
                ExpressionAttributeValues={
                    ":anchoring": "anchoring",
                    ":pending": "pending",
                    ":account": account_id,
                    ":region": region,
                    ":event": event_id,
                    ":event_hash": event_sha256,
                    ":request": request_id,
                    ":call_hash": call_event_sha256,
                    ":result_hash": result_event_sha256,
                    ":anchor": anchor_json,
                    ":receipt": receipt_json,
                    ":result": result_json,
                },
            )
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB prepared anchor checkpoint update failed") from exc
            updated_item = self._get(
                self._call_key(checkpoint["run_id"], checkpoint["call_id"])
            )
            if updated_item is None or updated_item.get("status") not in ("anchoring", "completed"):
                raise CloudTrailStoreError("CloudTrail checkpoint is not pending") from exc
            updated = self._checkpoint_row(updated_item)
            if updated is None or any(
                updated.get(key) != value for key, value in identity_fields.items()
            ) or not _same_anchor_claim_identity(updated.get("anchor_record"), anchor_record):
                raise CloudTrailStoreError(
                    "CloudTrail checkpoint replay differs from its prepared anchor claim"
                ) from exc
            return updated

        prepared = self.get_checkpoint(checkpoint_id)
        if (
            prepared is None
            or prepared.get("status") not in ("anchoring", "completed")
            or any(prepared.get(key) != value for key, value in identity_fields.items())
            or not _same_anchor_claim_identity(prepared.get("anchor_record"), anchor_record)
        ):
            raise CloudTrailStoreError("DynamoDB prepared anchor checkpoint could not be read back")
        return prepared

    def complete_checkpoint(
        self,
        *,
        checkpoint_id: str,
        anchor_proof: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        proof_json = canonical_json(anchor_proof)
        result_json = canonical_json(result)
        checkpoint = self.get_checkpoint(checkpoint_id)
        if checkpoint is None:
            raise CloudTrailStoreError("durable CloudTrail checkpoint does not exist")
        try:
            self.table.update_item(
                Key=self._call_key(checkpoint["run_id"], checkpoint["call_id"]),
                UpdateExpression=(
                    "SET #status = :completed, anchor_proof_json = :proof, "
                    "result_json = :result, completed_at = :completed_at"
                ),
                ConditionExpression="#status = :anchoring",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":completed": "completed",
                    ":anchoring": "anchoring",
                    ":proof": proof_json,
                    ":result": result_json,
                    ":completed_at": self._utc_now(),
                },
            )
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB checkpoint completion failed") from exc
            current = self.get_checkpoint(checkpoint_id)
            if current is None or current.get("status") != "completed":
                raise CloudTrailStoreError(
                    "CloudTrail checkpoint has no prepared external anchor claim"
                ) from exc
            if current.get("anchor_proof") != anchor_proof or current.get("result") != result:
                raise CloudTrailStoreError("completed CloudTrail checkpoint replay differs") from exc
            return current
        completed = self.get_checkpoint(checkpoint_id)
        if completed is None or completed.get("status") != "completed":
            raise CloudTrailStoreError("DynamoDB completed checkpoint could not be read back")
        return completed

    def pending_anchor_count(self) -> int:
        count = 0
        start_key = None
        while True:
            request: dict[str, Any] = {
                "FilterExpression": "#status = :anchoring",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {":anchoring": "anchoring"},
                "ProjectionExpression": "PK",
                "ConsistentRead": True,
            }
            if start_key is not None:
                request["ExclusiveStartKey"] = start_key
            try:
                response = self.table.scan(**request)
            except Exception as exc:
                raise CloudTrailStoreError("DynamoDB pending anchor count failed") from exc
            count += int(response.get("Count", 0))
            start_key = response.get("LastEvaluatedKey")
            if not start_key:
                return count

    @staticmethod
    def _utc_now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def lookup_rate_slot(
        self,
        *,
        account_id: str,
        region: str,
        min_interval_seconds: float,
    ) -> Iterator[float]:
        """Atomically reserve a shared account/Region request slot.

        All hosts use DynamoDB conditional UpdateItem to reserve monotonically
        increasing request-start times. A configurable skew margin is added
        beyond the requested interval; NTP/chrony synchronization is still
        required and pairwise host skew must remain below that margin.
        The context itself holds no process-local or cross-host lock after the
        slot has been reserved.
        """
        if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
            raise ValueError("account_id must be a 12-digit AWS account ID")
        if not isinstance(region, str) or not _REGION.fullmatch(region):
            raise ValueError("region must be a valid AWS Region identifier")
        if (
            not isinstance(min_interval_seconds, (int, float))
            or isinstance(min_interval_seconds, bool)
            or not 0 <= min_interval_seconds <= 10
        ):
            raise ValueError("min_interval_seconds must be between 0 and 10 seconds")

        key = {"PK": f"RATE#{account_id}#{region}", "SK": "LOOKUP"}
        deadline = time.monotonic() + self.rate_limit_wait_seconds
        interval = Decimal(str(float(min_interval_seconds)))
        skew_margin = Decimal(str(self.rate_limit_clock_skew_margin_seconds))
        reserved_interval = interval + skew_margin

        while True:
            now = Decimal(str(self._clock()))
            try:
                self.table.update_item(
                    Key=key,
                    UpdateExpression="SET next_allowed_at = :next",
                    ConditionExpression=(
                        "attribute_not_exists(next_allowed_at) OR next_allowed_at <= :now"
                    ),
                    ExpressionAttributeValues={
                        ":next": now + reserved_interval,
                        ":now": now,
                    },
                )
                reserved_at = now
                break
            except Exception as exc:
                if not _is_conditional_failure(exc):
                    raise CloudTrailStoreError("DynamoDB shared CloudTrail rate reservation failed") from exc
                current = self._get(key)
                if current is None:
                    wait = 0.01
                else:
                    try:
                        next_allowed = Decimal(str(current.get("next_allowed_at")))
                    except (InvalidOperation, TypeError, ValueError) as parse_error:
                        raise CloudTrailStoreError(
                            "DynamoDB shared rate-limit state is malformed"
                        ) from parse_error
                    wait = max(0.01, min(float(next_allowed - Decimal(str(self._clock()))), 0.25))
                if time.monotonic() >= deadline:
                    raise CloudTrailStoreError(
                        "timed out waiting for a shared CloudTrail account/Region rate slot"
                    ) from exc
                self._sleep(wait)

        yield float(reserved_at)
