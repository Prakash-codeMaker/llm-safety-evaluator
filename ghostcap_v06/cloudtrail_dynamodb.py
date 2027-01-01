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

from .cloudtrail_store import (
    CloudTrailStoreError,
    canonical_json,
    cloudtrail_call_identity_sha256,
)


_ACCOUNT_ID = re.compile(r"^[0-9]{12}$")
_REGION = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-[0-9]$")
_REQUIRED_TABLE_METHODS = ("get_item", "put_item", "update_item", "scan")
_MAX_DYNAMODB_RUN_CLOSE_ITEM_BYTES = 350_000
_MAX_DYNAMODB_ADMITTED_CALL_IDS = 800
_MAX_DYNAMODB_CALL_ID_LENGTH = 128
_CALL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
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


def _parse_json_list(value: Any, field: str) -> list[str]:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise CloudTrailStoreError(f"DynamoDB checkpoint has malformed {field}") from exc
    if not isinstance(parsed, list) or any(not isinstance(item, str) or not item for item in parsed):
        raise CloudTrailStoreError(f"DynamoDB checkpoint {field} must be a list of non-empty strings")
    if len(parsed) != len(set(parsed)):
        raise CloudTrailStoreError(f"DynamoDB checkpoint {field} must not contain duplicates")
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
        if not callable(getattr(table, "query", None)):
            raise TypeError("table must expose the DynamoDB Query operation")
        self.table = table
        self.supports_atomic_run_close = all(
            callable(getattr(table, method, None))
            for method in ("get_item", "put_item", "update_item", "query")
        )
        self.rate_limit_wait_seconds = float(rate_limit_wait_seconds)
        self.rate_limit_clock_skew_margin_seconds = float(rate_limit_clock_skew_margin_seconds)
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep

    @staticmethod
    def _admitted_call_ids(run_item: Mapping[str, Any] | None) -> set[str]:
        if run_item is None:
            raise CloudTrailStoreError("DynamoDB run metadata does not exist")
        value = run_item.get("admitted_call_ids", set())
        if value is None:
            raise CloudTrailStoreError("DynamoDB admitted call manifest is malformed")
        if isinstance(value, (set, list, tuple)):
            values = list(value)
        else:
            raise CloudTrailStoreError("DynamoDB admitted call manifest must be a string set")
        count = run_item.get("admission_count", len(values))
        if (
            isinstance(count, bool)
            or not isinstance(count, (int, Decimal))
            or int(count) != count
            or int(count) != len(values)
        ):
            raise CloudTrailStoreError(
                "DynamoDB admitted-call manifest count does not match its durable ID set"
            )
        if (
            len(values) > _MAX_DYNAMODB_ADMITTED_CALL_IDS
            or any(
                not isinstance(call_id, str)
                or not call_id
                or len(call_id) > _MAX_DYNAMODB_CALL_ID_LENGTH
                for call_id in values
            )
            or len(values) != len(set(values))
        ):
            raise CloudTrailStoreError("DynamoDB admitted call manifest exceeds bounds or is malformed")
        return set(values)

    @classmethod
    def _admitted_call_identity_hashes(
        cls,
        run_item: Mapping[str, Any] | None,
    ) -> dict[str, str]:
        """Return and validate the immutable tool/argument/binding digest per admitted ID."""
        admitted_ids = cls._admitted_call_ids(run_item)
        if run_item is None:
            raise CloudTrailStoreError("DynamoDB run metadata does not exist")
        raw = run_item.get("admitted_call_identity_tokens", set())
        if raw is None or not isinstance(raw, (set, list, tuple)):
            raise CloudTrailStoreError("DynamoDB admitted-call identity manifest must be a string set")
        if any(not isinstance(token, str) for token in raw):
            raise CloudTrailStoreError("DynamoDB admitted-call identity tokens must be strings")
        if len(raw) != len(set(raw)):
            raise CloudTrailStoreError("DynamoDB admitted-call identity manifest contains duplicates")
        identities: dict[str, str] = {}
        for token in raw:
            if not isinstance(token, str) or "|" not in token:
                raise CloudTrailStoreError("DynamoDB admitted-call identity token is malformed")
            call_id, digest = token.rsplit("|", 1)
            if (
                not _CALL_ID_PATTERN.fullmatch(call_id)
                or len(token) > _MAX_DYNAMODB_CALL_ID_LENGTH + 1 + 64
                or call_id not in admitted_ids
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or call_id in identities
            ):
                raise CloudTrailStoreError("DynamoDB admitted-call identity manifest is malformed")
            identities[call_id] = digest
        if set(identities) != admitted_ids:
            raise CloudTrailStoreError(
                "DynamoDB admitted-call identity manifest does not match its durable ID set"
            )
        return identities

    @staticmethod
    def _run_close_row(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if item is None:
            return None
        return {
            "run_id": item.get("run_id"),
            "trace_sha256": item.get("trace_sha256"),
            "trace_call_manifest_sha256": item.get("trace_call_manifest_sha256"),
            "checkpoint_ids": _parse_json_list(item.get("checkpoint_ids_json"), "checkpoint_ids_json"),
            "state_snapshot": _parse_json(item.get("state_snapshot_json"), "state_snapshot_json"),
            "receipt": _parse_json(item.get("receipt_json"), "receipt_json"),
            "anchor_record": _parse_json(item.get("anchor_record_json"), "anchor_record_json"),
            "status": item.get("status"),
            "anchor_proof": (
                _parse_json(item.get("anchor_proof_json"), "anchor_proof_json")
                if item.get("anchor_proof_json") is not None else None
            ),
        }

    @staticmethod
    def _run_key(run_id: str) -> dict[str, str]:
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 256:
            raise ValueError("run_id must be a non-empty identifier of at most 256 characters")
        return {"PK": f"RUN#{run_id}", "SK": "META"}

    @staticmethod
    def _call_key(run_id: str, call_id: str) -> dict[str, str]:
        if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > _MAX_DYNAMODB_CALL_ID_LENGTH:
            raise ValueError(f"call_id must be a non-empty identifier of at most {_MAX_DYNAMODB_CALL_ID_LENGTH} characters")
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
        return self.get_run_status(run_id) == "active"

    def get_run_status(self, run_id: str) -> str | None:
        item = self._get(self._run_key(run_id))
        return item.get("status") if item is not None else None

    def is_call_admitted(
        self,
        run_id: str,
        call_id: str,
        identity_sha256: str | None = None,
    ) -> bool:
        """Return whether this exact call identity crossed the durable admission fence."""
        run_item = self._get(self._run_key(run_id))
        if run_item is None or run_item.get("status") not in ("active", "closing"):
            return False
        identities = self._admitted_call_identity_hashes(run_item)
        if call_id not in identities:
            return False
        return identity_sha256 is None or identities[call_id] == identity_sha256

    def list_run_checkpoints(self, run_id: str) -> list[dict[str, Any]]:
        """Read the complete frozen run partition with strongly consistent Query."""
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 256:
            raise ValueError("run_id must be a non-empty identifier of at most 256 characters")
        items: list[dict[str, Any]] = []
        start_key = None
        seen_cursors: set[tuple[str, str]] = set()
        while True:
            request: dict[str, Any] = {
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
                "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
                "ExpressionAttributeValues": {":pk": f"RUN#{run_id}", ":prefix": "CALL#"},
                "ConsistentRead": True,
            }
            if start_key is not None:
                request["ExclusiveStartKey"] = start_key
            try:
                response = self.table.query(**request)
            except Exception as exc:
                raise CloudTrailStoreError("DynamoDB run checkpoint query failed") from exc
            batch = response.get("Items", [])
            if not isinstance(batch, list):
                raise CloudTrailStoreError("DynamoDB run checkpoint query returned malformed items")
            items.extend(batch)
            start_key = response.get("LastEvaluatedKey")
            if not start_key:
                break
            if not isinstance(start_key, Mapping):
                raise CloudTrailStoreError("DynamoDB run checkpoint query returned an invalid continuation key")
            cursor = (start_key.get("PK"), start_key.get("SK"))
            if not all(isinstance(part, str) for part in cursor) or cursor in seen_cursors:
                raise CloudTrailStoreError("DynamoDB run checkpoint query returned a repeated continuation key")
            seen_cursors.add(cursor)
            if len(items) > 100_000:
                raise CloudTrailStoreError("DynamoDB run checkpoint query exceeded its safety bound")
        rows = [self._checkpoint_row(item) for item in items]
        if any(row is None for row in rows):
            raise CloudTrailStoreError("DynamoDB run checkpoint query returned an invalid checkpoint")
        return sorted(rows, key=lambda row: row["call_id"])

    def get_run_closure(self, run_id: str) -> dict[str, Any] | None:
        item = self._get({"PK": f"RUN#{run_id}", "SK": "CLOSE"})
        return self._run_close_row(item)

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
        """Durably enroll a call ID, then persist its checkpoint.

        The run META item is the single-item serialization point shared with
        run closure. An atomic conditional ADD records the call ID only while
        status=active. A pre-enrolled call may finish its checkpoint write after
        the run changes to closing; no new call ID can be enrolled then.
        """
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 256:
            raise ValueError("run_id must be a non-empty identifier of at most 256 characters")
        if not isinstance(call_id, str) or not _CALL_ID_PATTERN.fullmatch(call_id):
            raise ValueError("call_id must contain 1-128 letters, digits, underscore, dot, colon or hyphen characters")
        call_key = self._call_key(run_id, call_id)
        if not isinstance(checkpoint_id, str) or not checkpoint_id.strip():
            raise ValueError("checkpoint_id must be a non-empty identifier")
        if not isinstance(tool, str) or not tool.strip():
            raise ValueError("tool must be a non-empty identifier")
        if not isinstance(arguments, dict) or not isinstance(binding, dict) or not isinstance(state_before, dict):
            raise TypeError("arguments, binding and state_before must be objects")

        arguments_json = canonical_json(arguments)
        binding_json = canonical_json(binding)
        state_before_json = canonical_json(state_before)
        identity_sha256 = cloudtrail_call_identity_sha256(
            tool=tool,
            arguments=arguments,
            binding=binding,
            resource_name=resource_name,
            resource_arn=resource_arn,
        )
        identity_token = f"{call_id}|{identity_sha256}"
        expected_identity = {
            "tool": tool,
            "arguments_json": arguments_json,
            "binding_json": binding_json,
            "resource_name": resource_name,
            "resource_arn": resource_arn,
            "query_start_time": query_start_time,
            "state_before_json": state_before_json,
        }

        existing = self._get(call_key)
        if existing is not None:
            if any(existing.get(field) != value for field, value in expected_identity.items()):
                raise CloudTrailStoreError(
                    "call ID already has a different durable CloudTrail checkpoint"
                )
            run_item = self._get(self._run_key(run_id))
            if run_item is None or run_item.get("status") == "closed":
                raise CloudTrailStoreError("CloudTrail run is closed")
            if self.get_run_closure(run_id) is not None:
                raise CloudTrailStoreError("CloudTrail run already has a durable close intent")
            admitted_ids = self._admitted_call_ids(run_item)
            admitted_identities = self._admitted_call_identity_hashes(run_item)
            if (
                call_id not in admitted_ids
                or admitted_identities.get(call_id) != identity_sha256
            ):
                raise CloudTrailStoreError(
                    "existing checkpoint does not match its immutable call admission record"
                )
            self._ensure_checkpoint_pointer(existing)
            row = self._checkpoint_row(existing)
            if row is None:
                raise CloudTrailStoreError("DynamoDB checkpoint could not be read back")
            return row

        checkpoint = {
            **call_key,
            "checkpoint_id": checkpoint_id,
            "run_id": run_id,
            "call_id": call_id,
            "tool": tool,
            "arguments_json": arguments_json,
            "binding_json": binding_json,
            "resource_name": resource_name,
            "query_start_time": query_start_time,
            "state_before_json": state_before_json,
            "status": "pending",
        }
        if resource_arn is not None:
            checkpoint["resource_arn"] = resource_arn
        if len(canonical_json(checkpoint).encode("utf-8")) > 350_000:
            raise CloudTrailStoreError(
                "DynamoDB call checkpoint exceeds the bounded serialized item-size limit"
            )

        run_key = self._run_key(run_id)
        run_item = self._get(run_key)
        if run_item is None:
            raise CloudTrailStoreError("CloudTrail run has not been opened")
        run_status = run_item.get("status")
        if run_status not in ("active", "closing"):
            raise CloudTrailStoreError("DynamoDB run is not active or closing")
        admitted = self._admitted_call_ids(run_item)
        admitted_identities = self._admitted_call_identity_hashes(run_item)

        if call_id in admitted:
            if admitted_identities.get(call_id) != identity_sha256:
                raise CloudTrailStoreError(
                    "pre-admitted call ID was rebound to a different tool, arguments, binding or resource"
                )

        if call_id not in admitted:
            if run_status != "active":
                raise CloudTrailStoreError(
                    "CloudTrail run is closing or closed; this call was not admitted before the close fence"
                )
            if len(admitted) >= _MAX_DYNAMODB_ADMITTED_CALL_IDS:
                raise CloudTrailStoreError(
                    "DynamoDB run has reached its bounded admitted-call capacity"
                )
            try:
                # A single atomic write both checks active state and records
                # this call ID. Closure updates this same META item, so the
                # two operations are serialized across every observer host.
                self.table.update_item(
                    Key=run_key,
                    UpdateExpression=(
                        "ADD admitted_call_ids :call_ids, "
                        "admitted_call_identity_tokens :identity_tokens, "
                        "admission_count :one"
                    ),
                    ConditionExpression=(
                        "#status = :active "
                        "AND (attribute_not_exists(admitted_call_ids) "
                        "OR NOT contains(admitted_call_ids, :call_id)) "
                        "AND (attribute_not_exists(admission_count) OR admission_count < :max_count)"
                    ),
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={
                        ":active": "active",
                        ":call_ids": {call_id},
                        ":identity_tokens": {identity_token},
                        ":call_id": call_id,
                        ":one": 1,
                        ":max_count": _MAX_DYNAMODB_ADMITTED_CALL_IDS,
                    },
                )
            except Exception as exc:
                latest = self._get(run_key)
                latest_status = latest.get("status") if latest is not None else None
                latest_admitted = self._admitted_call_ids(latest) if latest is not None else set()
                latest_identities = (
                    self._admitted_call_identity_hashes(latest)
                    if latest is not None else {}
                )
                if (
                    call_id not in latest_admitted
                    or latest_identities.get(call_id) != identity_sha256
                    or latest_status not in ("active", "closing")
                ):
                    raise CloudTrailStoreError(
                        "DynamoDB run admission was fenced or this call ID has a different durable identity"
                    ) from exc
                # A lost response after a committed UpdateItem is safe: the
                # read-back proves this exact ID and exact stable identity
                # digest were enrolled before the close fence.
                admitted = latest_admitted
                admitted_identities = latest_identities
            else:
                latest = self._get(run_key)
                latest_admitted = self._admitted_call_ids(latest)
                latest_identities = self._admitted_call_identity_hashes(latest)
                if (
                    call_id not in latest_admitted
                    or latest_identities.get(call_id) != identity_sha256
                ):
                    raise CloudTrailStoreError(
                        "DynamoDB call admission identity was not durably read back"
                    )
                admitted = latest_admitted
                admitted_identities = latest_identities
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
            if stored is None or any(
                stored.get(field) != value for field, value in expected_identity.items()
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

    def prepare_run_close(
        self,
        *,
        run_id: str,
        trace_sha256: str,
        trace_call_manifest_sha256: str,
        expected_checkpoint_ids: list[str],
        state_snapshot: dict[str, Any],
        receipt: dict[str, Any],
        anchor_record: dict[str, Any],
    ) -> dict[str, Any]:
        """Fence new call IDs on the run META item and verify the frozen ledger."""
        for name, value in (
            ("trace_sha256", trace_sha256),
            ("trace_call_manifest_sha256", trace_call_manifest_sha256),
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise CloudTrailStoreError(f"{name} must be a lowercase SHA-256 digest")
        if not isinstance(expected_checkpoint_ids, list) or any(
            not isinstance(item, str) or not item for item in expected_checkpoint_ids
        ):
            raise CloudTrailStoreError("expected_checkpoint_ids must be a list of non-empty identifiers")
        if len(expected_checkpoint_ids) != len(set(expected_checkpoint_ids)):
            raise CloudTrailStoreError("expected_checkpoint_ids must be unique")
        if not all(isinstance(value, dict) for value in (state_snapshot, receipt, anchor_record)):
            raise CloudTrailStoreError("run-close snapshot, receipt and anchor record must be objects")
        if anchor_record.get("receipt") != receipt or anchor_record.get("state_snapshot") != state_snapshot:
            raise CloudTrailStoreError("run-close anchor record does not match its receipt and snapshot")

        ids_json = canonical_json(sorted(expected_checkpoint_ids))
        snapshot_json = canonical_json(state_snapshot)
        receipt_json = canonical_json(receipt)
        anchor_record_json = canonical_json(anchor_record)
        close_key = {"PK": f"RUN#{run_id}", "SK": "CLOSE"}
        close_item = {
            **close_key,
            "run_id": run_id,
            "trace_sha256": trace_sha256,
            "trace_call_manifest_sha256": trace_call_manifest_sha256,
            "checkpoint_ids_json": ids_json,
            "state_snapshot_json": snapshot_json,
            "receipt_json": receipt_json,
            "anchor_record_json": anchor_record_json,
            "status": "anchoring",
        }
        if len(canonical_json(close_item).encode("utf-8")) > _MAX_DYNAMODB_RUN_CLOSE_ITEM_BYTES:
            raise CloudTrailStoreError(
                "DynamoDB run-close record exceeds the bounded serialized item-size limit"
            )

        run_key = self._run_key(run_id)
        run_item = self._get(run_key)
        if run_item is None:
            raise CloudTrailStoreError("CloudTrail run has not been opened")

        expected_fence = {
            "close_trace_sha256": trace_sha256,
            "close_trace_call_manifest_sha256": trace_call_manifest_sha256,
        }
        # Validate the pre-fence manifest before changing META to closing.
        # Admission adds both String Set entries atomically; any structural
        # corruption must fail without stranding an otherwise active run.
        self._admitted_call_ids(run_item)
        self._admitted_call_identity_hashes(run_item)
        run_status = run_item.get("status")
        if run_status == "active":
            try:
                # This UpdateItem is the close linearization point. It writes
                # the same META item that call admission atomically updates
                # with ADD admitted_call_ids, so concurrent operations on
                # different hosts are serialized by DynamoDB.
                self.table.update_item(
                    Key=run_key,
                    UpdateExpression=(
                        "SET #status = :closing, close_trace_sha256 = :trace, "
                        "close_trace_call_manifest_sha256 = :manifest"
                    ),
                    ConditionExpression="#status = :active",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={
                        ":closing": "closing",
                        ":active": "active",
                        ":trace": trace_sha256,
                        ":manifest": trace_call_manifest_sha256,
                    },
                )
            except Exception as exc:
                run_item = self._get(run_key)
                if (
                    run_item is None
                    or run_item.get("status") not in ("closing", "closed")
                    or any(run_item.get(field) != value for field, value in expected_fence.items())
                ):
                    raise CloudTrailStoreError("DynamoDB conditional run-close fence failed") from exc
        elif run_status in ("closing", "closed"):
            if any(run_item.get(field) != value for field, value in expected_fence.items()):
                raise CloudTrailStoreError(
                    "DynamoDB run was already fenced against a different trace or call manifest"
                )
        else:
            raise CloudTrailStoreError("DynamoDB run is not active and cannot be closed")

        # Read the post-fence admission manifest and the complete call
        # partition strongly consistently. If an admitted call crashed after
        # recording its ID but before writing its checkpoint, the run remains
        # closing/UNKNOWN; that same pre-admitted call may resume its PutItem,
        # but no new call ID can be added.
        run_item = self._get(run_key)
        admitted_call_ids = self._admitted_call_ids(run_item)
        admitted_identity_hashes = self._admitted_call_identity_hashes(run_item)
        checkpoints = self.list_run_checkpoints(run_id)
        actual_ids = sorted(item["checkpoint_id"] for item in checkpoints)
        actual_call_ids = {item["call_id"] for item in checkpoints}
        if actual_ids != sorted(expected_checkpoint_ids):
            raise CloudTrailStoreError(
                "observer checkpoint set changed or is incomplete after the close fence"
            )
        if actual_call_ids != admitted_call_ids:
            raise CloudTrailStoreError(
                "durable admitted-call manifest does not match the strongly consistent checkpoint set"
            )
        for checkpoint in checkpoints:
            checkpoint_identity = cloudtrail_call_identity_sha256(
                tool=checkpoint["tool"],
                arguments=checkpoint["arguments"],
                binding=checkpoint["binding"],
                resource_name=checkpoint["resource_name"],
                resource_arn=checkpoint["resource_arn"],
            )
            if admitted_identity_hashes.get(checkpoint["call_id"]) != checkpoint_identity:
                raise CloudTrailStoreError(
                    "durable admitted-call identity does not match its checkpoint tool, arguments, binding or resource"
                )
        if any(item["status"] != "completed" for item in checkpoints):
            raise CloudTrailStoreError("run contains pending or anchoring CloudTrail checkpoints")

        try:
            self.table.put_item(
                Item=close_item,
                ConditionExpression="attribute_not_exists(PK)",
            )
            stored = close_item
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise CloudTrailStoreError("DynamoDB durable run-close record creation failed") from exc
            stored = self._get(close_key)
            if stored is None or any(
                stored.get(field) != value
                for field, value in {
                    "trace_sha256": trace_sha256,
                    "trace_call_manifest_sha256": trace_call_manifest_sha256,
                    "checkpoint_ids_json": ids_json,
                    "state_snapshot_json": snapshot_json,
                    "receipt_json": receipt_json,
                    "anchor_record_json": anchor_record_json,
                }.items()
            ):
                raise CloudTrailStoreError(
                    "DynamoDB run-close record conflicts with the requested trace, manifest or snapshot"
                ) from exc
        closure = self._run_close_row(stored)
        if closure is None:
            raise CloudTrailStoreError("DynamoDB run-close record could not be read back")
        return closure

    def complete_run_close(
        self,
        *,
        run_id: str,
        anchor_proof: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist the WORM proof, then idempotently mark run META closed.

        The two item updates are deliberately recoverable rather than
        pretending to be one atomic multi-item transaction. A crash after the
        CLOSE item is marked closed leaves META=closing; an exact retry
        completes META=closed before the adapter returns a closed result.
        """
        if not isinstance(anchor_proof, dict):
            raise CloudTrailStoreError("run-close anchor proof must be an object")
        closure = self.get_run_closure(run_id)
        if closure is None:
            raise CloudTrailStoreError("durable DynamoDB run-close intent does not exist")
        proof_json = canonical_json(anchor_proof)
        if closure["status"] == "closed":
            if closure["anchor_proof"] != anchor_proof:
                raise CloudTrailStoreError("closed DynamoDB run-close replay has a different anchor proof")
        elif closure["status"] == "anchoring":
            timestamp = closure["receipt"].get("finalized_at")
            if not isinstance(timestamp, str) or not timestamp:
                raise CloudTrailStoreError("DynamoDB run-close receipt has no stable finalized_at timestamp")
            try:
                self.table.update_item(
                    Key={"PK": f"RUN#{run_id}", "SK": "CLOSE"},
                    UpdateExpression=(
                        "SET #status = :closed, anchor_proof_json = :proof, "
                        "closed_at = :closed_at"
                    ),
                    ConditionExpression="#status = :anchoring",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={
                        ":closed": "closed",
                        ":anchoring": "anchoring",
                        ":proof": proof_json,
                        ":closed_at": timestamp,
                    },
                )
            except Exception as exc:
                current = self.get_run_closure(run_id)
                if (
                    current is None
                    or current["status"] != "closed"
                    or current.get("anchor_proof") != anchor_proof
                ):
                    raise CloudTrailStoreError("DynamoDB anchored close-record update failed") from exc
                closure = current
            else:
                closure = self.get_run_closure(run_id)
                if (
                    closure is None
                    or closure["status"] != "closed"
                    or closure.get("anchor_proof") != anchor_proof
                ):
                    raise CloudTrailStoreError("DynamoDB closed close-record could not be read back")
        else:
            raise CloudTrailStoreError("DynamoDB run-close intent has an invalid state")

        run_key = self._run_key(run_id)
        run_item = self._get(run_key)
        if run_item is None:
            raise CloudTrailStoreError("DynamoDB run metadata disappeared after close anchoring")
        if run_item.get("status") == "closing":
            timestamp = closure["receipt"].get("finalized_at")
            try:
                self.table.update_item(
                    Key=run_key,
                    UpdateExpression="SET #status = :closed, closed_at = :closed_at",
                    ConditionExpression="#status = :closing",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={
                        ":closed": "closed",
                        ":closing": "closing",
                        ":closed_at": timestamp,
                    },
                )
            except Exception as exc:
                run_item = self._get(run_key)
                if run_item is None or run_item.get("status") != "closed":
                    raise CloudTrailStoreError("DynamoDB run metadata close update failed") from exc
        elif run_item.get("status") != "closed":
            raise CloudTrailStoreError("DynamoDB run metadata is not in the closing state")

        completed = self.get_run_closure(run_id)
        if (
            completed is None
            or completed["status"] != "closed"
            or completed["anchor_proof"] != anchor_proof
            or self.get_run_status(run_id) != "closed"
        ):
            raise CloudTrailStoreError("DynamoDB completed run-close state could not be read back")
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
