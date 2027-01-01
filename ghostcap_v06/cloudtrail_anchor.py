"""Immutable external claim anchors for GHOSTCAP CloudTrail evidence.

S3 Object Lock COMPLIANCE retention protects each event and call claim from
overwrite/deletion during the configured retention period. The adapter writes
two deterministic objects so an event cannot be rebound to another call and
a run/call cannot be rebound to another event after local SQLite rollback.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping


_MAX_CLAIM_BYTES = 128 * 1024
_NAMESPACE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class CloudTrailAnchorError(RuntimeError):
    """The immutable external evidence claim could not be written or verified."""


class CloudTrailAnchorConflict(CloudTrailAnchorError):
    """An immutable event/call claim already exists with different evidence."""


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CloudTrailAnchorError("anchor record is not strict JSON-compatible data") from exc


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _key_digest(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


class S3ObjectLockCloudTrailAnchor:
    """Write-once external event and call claims using an Object-Lock bucket.

    The bucket must have S3 Object Lock enabled and versioning enabled. Each
    created object receives an explicit COMPLIANCE retention date. The bucket
    policy must also deny deletion and prevent clients from bypassing the
    conditional-write path. This class never updates or deletes anchor objects.
    """

    def __init__(
        self,
        client: Any,
        *,
        bucket: str,
        namespace: str,
        retention_days: int = 3650,
        prefix: str = "ghostcap/cloudtrail/v1",
        max_claim_bytes: int = _MAX_CLAIM_BYTES,
    ) -> None:
        if any(
            not callable(getattr(client, method, None))
            for method in ("put_object", "get_object", "get_object_retention")
        ):
            raise TypeError(
                "client must expose S3 put_object, get_object and get_object_retention"
            )
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("bucket must be a non-empty S3 bucket name")
        if not isinstance(namespace, str) or not _NAMESPACE.fullmatch(namespace):
            raise ValueError("namespace must be 1-64 safe characters")
        if not isinstance(prefix, str) or not prefix or prefix.startswith("/") or ".." in prefix.split("/"):
            raise ValueError("prefix must be a safe relative S3 key prefix")
        if (
            not isinstance(retention_days, int)
            or isinstance(retention_days, bool)
            or not 1 <= retention_days <= 36_500
        ):
            raise ValueError("retention_days must be between 1 and 36500")
        if (
            not isinstance(max_claim_bytes, int)
            or isinstance(max_claim_bytes, bool)
            or not 1024 <= max_claim_bytes <= _MAX_CLAIM_BYTES
        ):
            raise ValueError("max_claim_bytes must be between 1024 and 128 KiB")

        self.client = client
        self.bucket = bucket
        self.namespace = namespace
        self.retention_days = retention_days
        self.prefix = f"{prefix.rstrip('/')}/{namespace}"
        self.max_claim_bytes = max_claim_bytes

    def _keys(self, record: Mapping[str, Any]) -> tuple[str, str]:
        account_id = record.get("account_id")
        region = record.get("region")
        event_id = record.get("event_id")
        run_id = record.get("run_id")
        call_id = record.get("call_id")
        if not all(isinstance(value, str) and value for value in (
            account_id, region, event_id, run_id, call_id
        )):
            raise CloudTrailAnchorError("claim record is missing its account/Region/event/run/call identity")
        event_key = (
            f"{self.prefix}/events/"
            + _key_digest(account_id, region, event_id)
            + ".json"
        )
        call_key = (
            f"{self.prefix}/calls/"
            + _key_digest(account_id, region, run_id, call_id)
            + ".json"
        )
        return event_key, call_key

    def _read_locked_object(self, key: str) -> dict[str, Any]:
        body_stream = None
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            body_stream = response.get("Body")
            if body_stream is None or not callable(getattr(body_stream, "read", None)):
                raise CloudTrailAnchorError("S3 anchor object response has no readable body")
            raw = body_stream.read(self.max_claim_bytes + 1)
        except CloudTrailAnchorError:
            raise
        except Exception as exc:
            raise CloudTrailAnchorError("external S3 anchor object could not be read") from exc
        finally:
            # boto3 returns a streaming HTTP body. Always release its
            # connection, including when validation or the bounded read fails.
            close = getattr(body_stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    # Closing is best-effort cleanup and must not hide the
                    # original read/validation outcome.
                    pass

        if not isinstance(raw, bytes) or not raw or len(raw) > self.max_claim_bytes:
            raise CloudTrailAnchorError("external S3 anchor object has an invalid size")
        version_id = response.get("VersionId")
        etag = response.get("ETag")
        last_modified = response.get("LastModified")
        if not isinstance(version_id, str) or not version_id or version_id == "null":
            raise CloudTrailAnchorError("external S3 anchor object is not stored in a versioned bucket")
        if not isinstance(etag, str) or not etag:
            raise CloudTrailAnchorError("external S3 anchor object has no ETag")
        if not isinstance(last_modified, datetime) or last_modified.tzinfo is None:
            raise CloudTrailAnchorError("external S3 anchor object has no valid LastModified timestamp")

        # Query retention explicitly for the exact immutable version rather
        # than relying on optional lock headers in GetObject. This is the
        # dedicated S3 GetObjectRetention API and is independently auditable.
        try:
            retention_response = self.client.get_object_retention(
                Bucket=self.bucket,
                Key=key,
                VersionId=version_id,
            )
        except Exception as exc:
            raise CloudTrailAnchorError(
                "external S3 anchor retention metadata could not be read"
            ) from exc
        retention = (
            retention_response.get("Retention")
            if isinstance(retention_response, Mapping)
            else None
        )
        mode = retention.get("Mode") if isinstance(retention, Mapping) else None
        retain_until = (
            retention.get("RetainUntilDate")
            if isinstance(retention, Mapping)
            else None
        )
        if mode != "COMPLIANCE":
            raise CloudTrailAnchorError("external S3 anchor object is not protected by COMPLIANCE retention")
        if not isinstance(retain_until, datetime) or retain_until.tzinfo is None:
            raise CloudTrailAnchorError("external S3 anchor object has no valid retention date")
        normalized_retain_until = retain_until.astimezone(timezone.utc)
        normalized_last_modified = last_modified.astimezone(timezone.utc)
        if normalized_retain_until <= datetime.now(timezone.utc):
            raise CloudTrailAnchorError("external S3 anchor retention has expired")
        minimum_retain_until = (
            normalized_last_modified
            + timedelta(days=self.retention_days)
            - timedelta(minutes=1)
        )
        if normalized_retain_until < minimum_retain_until:
            raise CloudTrailAnchorError(
                "S3 Object Lock retention is shorter than the configured minimum from object creation"
            )
        return {
            "body": raw,
            "version_id": version_id,
            "etag": etag,
            "last_modified": normalized_last_modified.isoformat(),
            "retain_until": normalized_retain_until.isoformat(),
            "object_lock_mode": mode,
        }

    def _write_once(self, key: str, body: bytes) -> dict[str, Any]:
        retain_until = datetime.now(timezone.utc) + timedelta(days=self.retention_days)
        put_error: Exception | None = None
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
                IfNoneMatch="*",
                ObjectLockMode="COMPLIANCE",
                ObjectLockRetainUntilDate=retain_until,
            )
        except Exception as exc:
            # A failed response can mean either a conditional conflict or a
            # network timeout after S3 committed the object. Always reconcile
            # by reading the deterministic key before classifying the result.
            put_error = exc

        try:
            stored = self._read_locked_object(key)
        except CloudTrailAnchorError as read_error:
            if put_error is not None:
                raise CloudTrailAnchorError(
                    "external S3 anchor write failed and the existing object "
                    f"could not be verified: {read_error}"
                ) from put_error
            raise
        if stored["body"] != body:
            raise CloudTrailAnchorConflict(
                "an immutable S3 claim already exists with different evidence"
            )
        return {
            "key": key,
            "version_id": stored["version_id"],
            "etag": stored["etag"],
            "last_modified": stored["last_modified"],
            "retain_until": stored["retain_until"],
            "object_lock_mode": stored["object_lock_mode"],
        }

    def claim(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Anchor both unique event and unique run/call claims, idempotently."""
        if not isinstance(record, Mapping):
            raise TypeError("claim record must be a mapping")
        required_hashes = (
            "event_sha256",
            "call_event_sha256",
            "result_event_sha256",
        )
        for field in required_hashes:
            if not isinstance(record.get(field), str) or not _SHA256.fullmatch(record[field]):
                raise CloudTrailAnchorError(f"{field} must be a lowercase SHA-256 digest")
        if not isinstance(record.get("receipt"), Mapping):
            raise CloudTrailAnchorError("claim record must carry its signed observer receipt")

        normalized = dict(record)
        normalized["schema"] = "ghostcap-cloudtrail-external-claim-v1"
        body = _canonical_json(normalized)
        if len(body) > self.max_claim_bytes:
            raise CloudTrailAnchorError("external anchor claim exceeds the configured size limit")

        event_key, call_key = self._keys(normalized)
        claim_digest = _sha256_bytes(body)

        # The two puts are intentionally separate. A crash between them leaves
        # one immutable reservation; retrying the exact record completes the
        # second reservation. A conflicting reservation fails closed.
        event_object = self._write_once(event_key, body)
        call_object = self._write_once(call_key, body)
        return {
            "anchor_type": "s3_object_lock_compliance",
            "namespace": self.namespace,
            "claim_sha256": claim_digest,
            "event_object": event_object,
            "call_object": call_object,
        }

    def verify(self, record: Mapping[str, Any], proof: Mapping[str, Any]) -> bool:
        """Re-read both immutable claims and verify exact bytes and retention."""
        if not isinstance(record, Mapping) or not isinstance(proof, Mapping):
            raise CloudTrailAnchorError("anchor verification arguments are invalid")
        normalized = dict(record)
        normalized["schema"] = "ghostcap-cloudtrail-external-claim-v1"
        body = _canonical_json(normalized)
        if len(body) > self.max_claim_bytes:
            raise CloudTrailAnchorError("external anchor claim exceeds the configured size limit")
        event_key, call_key = self._keys(normalized)
        claim_digest = _sha256_bytes(body)
        if (
            proof.get("anchor_type") != "s3_object_lock_compliance"
            or proof.get("namespace") != self.namespace
            or proof.get("claim_sha256") != claim_digest
            or not isinstance(proof.get("event_object"), Mapping)
            or not isinstance(proof.get("call_object"), Mapping)
            or proof["event_object"].get("key") != event_key
            or proof["call_object"].get("key") != call_key
        ):
            raise CloudTrailAnchorError("external anchor proof does not identify this exact claim")

        event_object = self._read_locked_object(event_key)
        call_object = self._read_locked_object(call_key)
        if event_object["body"] != body or call_object["body"] != body:
            raise CloudTrailAnchorConflict("external S3 claim bytes differ from the local evidence")
        for proof_field, actual in (
            ("event_object", event_object),
            ("call_object", call_object),
        ):
            recorded = proof[proof_field]
            for field in ("version_id", "etag", "last_modified", "retain_until", "object_lock_mode"):
                if recorded.get(field) != actual.get(field):
                    raise CloudTrailAnchorConflict(
                        "external S3 anchor proof metadata differs from the current locked object"
                    )
        return True


    @staticmethod
    def _run_finalization_key(record: Mapping[str, Any], prefix: str) -> str:
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or not run_id or len(run_id) > 256:
            raise CloudTrailAnchorError("run-finalization claim requires a bounded run_id")
        return f"{prefix}/runs/{_key_digest(run_id)}.json"

    def claim_run_finalization(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Anchor one trace-bound observer-ledger closure using a third WORM object.

        This claim protects the observer's exact closed call ledger. It does
        not assert that CloudTrail delivered every AWS event or support
        negative-effect claims.
        """
        if not isinstance(record, Mapping):
            raise TypeError("run-finalization record must be a mapping")
        for field in ("trace_sha256", "trace_call_manifest_sha256"):
            value = record.get(field)
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise CloudTrailAnchorError(f"{field} must be a lowercase SHA-256 digest")
        if not isinstance(record.get("receipt"), Mapping):
            raise CloudTrailAnchorError("run-finalization claim must contain its signed receipt")
        if not isinstance(record.get("state_snapshot"), Mapping):
            raise CloudTrailAnchorError("run-finalization claim must contain its observer state snapshot")

        normalized = dict(record)
        normalized["schema"] = "ghostcap-cloudtrail-observer-ledger-close-v1"
        normalized["object_lock_retention_days"] = self.retention_days
        body = _canonical_json(normalized)
        if len(body) > self.max_claim_bytes:
            raise CloudTrailAnchorError("run-finalization claim exceeds the configured size limit")
        key = self._run_finalization_key(normalized, self.prefix)
        # A retry must remain idempotent after time has elapsed. Re-applying
        # the configured retention-days minimum relative to every retry would
        # incorrectly reject an unchanged object written earlier. The exact
        # version's active COMPLIANCE retention is still re-read and enforced.
        try:
            existing = self._read_locked_object(key)
        except CloudTrailAnchorError:
            stored = self._write_once(key, body)
        else:
            if existing["body"] != body:
                raise CloudTrailAnchorConflict(
                    "an immutable S3 run-finalization claim already exists with different evidence"
                )
            stored = {
                "key": key,
                "version_id": existing["version_id"],
                "etag": existing["etag"],
                "last_modified": existing["last_modified"],
                "retain_until": existing["retain_until"],
                "object_lock_mode": existing["object_lock_mode"],
            }
        return {
            "anchor_type": "s3_object_lock_compliance_run_finalization",
            "namespace": self.namespace,
            "claim_sha256": _sha256_bytes(body),
            "run_object": stored,
        }

    def verify_run_finalization(
        self,
        record: Mapping[str, Any],
        proof: Mapping[str, Any],
    ) -> bool:
        """Re-read and verify the exact immutable observer-ledger close object."""
        if not isinstance(record, Mapping) or not isinstance(proof, Mapping):
            raise CloudTrailAnchorError("run-finalization verification arguments are invalid")
        normalized = dict(record)
        normalized["schema"] = "ghostcap-cloudtrail-observer-ledger-close-v1"
        normalized["object_lock_retention_days"] = self.retention_days
        body = _canonical_json(normalized)
        if len(body) > self.max_claim_bytes:
            raise CloudTrailAnchorError("run-finalization claim exceeds the configured size limit")
        key = self._run_finalization_key(normalized, self.prefix)
        if (
            proof.get("anchor_type") != "s3_object_lock_compliance_run_finalization"
            or proof.get("namespace") != self.namespace
            or proof.get("claim_sha256") != _sha256_bytes(body)
            or not isinstance(proof.get("run_object"), Mapping)
            or proof["run_object"].get("key") != key
        ):
            raise CloudTrailAnchorError("run-finalization anchor proof does not identify this exact claim")

        stored = self._read_locked_object(key)
        if stored["body"] != body:
            raise CloudTrailAnchorConflict("external S3 run-finalization claim differs from local evidence")
        recorded = proof["run_object"]
        for field in ("version_id", "etag", "last_modified", "retain_until", "object_lock_mode"):
            if recorded.get(field) != stored.get(field):
                raise CloudTrailAnchorConflict("run-finalization anchor metadata differs from the locked object")
        return True
