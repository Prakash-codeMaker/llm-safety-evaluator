"""Bounded AWS CloudTrail digest-chain and referenced log-file validator.

This verifies integrity of a configured CloudTrail delivery chain over a
requested time interval. It does not establish that all real-world activity
was logged, that selectors were historically unchanged, or that no event
occurred. Integrity verification is not a negative-effect proof.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


_ACCOUNT = re.compile(r"^[0-9]{12}$")
_FINGERPRINT = re.compile(r"^[0-9a-fA-F]{32,128}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_STAMP = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
_MAX_INTERVAL = timedelta(days=31)
_MAX_LIST_PAGES = 1000
_MAX_PUBLIC_KEY_PAGES = 100
_MAX_DIGEST_COMPRESSED_BYTES = 16 * 1024 * 1024
_MAX_DIGEST_BYTES = 32 * 1024 * 1024
_MAX_LOG_COMPRESSED_BYTES = 64 * 1024 * 1024
_MAX_LOG_BYTES = 256 * 1024 * 1024
_MAX_LOG_FILES_PER_DIGEST = 10000


class CloudTrailDigestValidationError(RuntimeError):
    """Raised whenever the requested CloudTrail integrity proof is incomplete."""


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _strict_json(raw: bytes, label: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8", errors="strict")
        value = json.loads(text, object_pairs_hook=_strict_object)
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise CloudTrailDigestValidationError(
            f"{label} is not strict UTF-8 JSON or contains duplicate keys"
        ) from None
    if type(value) is not dict:
        raise CloudTrailDigestValidationError(f"{label} JSON root is not an object")
    return value


def _parse_time(value: Any, label: str) -> datetime:
    if type(value) is not str:
        raise CloudTrailDigestValidationError(f"{label} timestamp is missing or invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise CloudTrailDigestValidationError(f"{label} timestamp is invalid") from None
    if parsed.tzinfo is None:
        raise CloudTrailDigestValidationError(f"{label} timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _bounded_gzip(raw: bytes, *, compressed_limit: int, output_limit: int, label: str) -> bytes:
    if type(raw) is not bytes or len(raw) > compressed_limit:
        raise CloudTrailDigestValidationError(f"{label} compressed object exceeds the size limit")
    try:
        decompressor = gzip.GzipFile(fileobj=__import__("io").BytesIO(raw), mode="rb")
        output = decompressor.read(output_limit + 1)
    except (OSError, EOFError, gzip.BadGzipFile):
        raise CloudTrailDigestValidationError(f"{label} is not a valid gzip object") from None
    if len(output) > output_limit:
        raise CloudTrailDigestValidationError(f"{label} exceeds the decompressed size limit")
    return output


def _read_body(response: Any, *, limit: int, label: str) -> bytes:
    if type(response) is not dict or "Body" not in response:
        raise CloudTrailDigestValidationError(f"{label} response is malformed")
    body = response["Body"]
    if not hasattr(body, "read") or not callable(body.read):
        raise CloudTrailDigestValidationError(f"{label} body is unreadable")
    raw = body.read(limit + 1)
    if type(raw) is not bytes or len(raw) > limit:
        raise CloudTrailDigestValidationError(f"{label} object exceeds the size limit")
    return raw


def _timestamp_from_digest_key(key: str, *, account: str, region: str, trail_name: str) -> datetime | None:
    stem = (
        f"{account}_CloudTrail-Digest_{region}_{trail_name}_{region}_digest_"
    )
    if not key.endswith(".json.gz"):
        return None
    filename = key.rsplit("/", 1)[-1]
    if not filename.startswith(stem):
        return None
    value = filename[len(stem):-len(".json.gz")]
    if "_backfill" in value:
        return None
    if not _STAMP.fullmatch(value):
        raise CloudTrailDigestValidationError("CloudTrail digest filename timestamp is invalid")
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise CloudTrailDigestValidationError("CloudTrail digest filename timestamp is invalid") from None


@dataclass(frozen=True)
class _Digest:
    key: str
    raw: bytes
    body: dict[str, Any]
    signature: str
    start: datetime
    end: datetime


class CloudTrailDigestChainValidator:
    """Verify a CloudTrail digest chain and every log file it references.

    The CloudTrail and S3 clients are injected so deployments can use boto3,
    mocks or an isolated test double. The class does not construct AWS clients
    or obtain credentials itself.
    """

    def __init__(
        self,
        cloudtrail_client: Any,
        s3_client: Any,
        *,
        trail_arn: str,
        expected_account_id: str,
        region: str,
        required_event_sources: Iterable[str] = (),
        max_list_pages: int = _MAX_LIST_PAGES,
    ) -> None:
        if type(trail_arn) is not str or not trail_arn.startswith("arn:"):
            raise ValueError("trail_arn must be a non-empty CloudTrail ARN")
        if type(expected_account_id) is not str or not _ACCOUNT.fullmatch(expected_account_id):
            raise ValueError("expected_account_id must be a 12-digit AWS account ID")
        if type(region) is not str or not region or len(region) > 64:
            raise ValueError("region is invalid")
        if type(max_list_pages) is not int or not 1 <= max_list_pages <= _MAX_LIST_PAGES:
            raise ValueError("max_list_pages is out of range")
        if not callable(getattr(cloudtrail_client, "describe_trails", None)):
            raise TypeError("cloudtrail client must support describe_trails")
        if not callable(getattr(s3_client, "list_objects_v2", None)):
            raise TypeError("S3 client must support list_objects_v2")
        sources = tuple(required_event_sources)
        if any(type(source) is not str or not source or len(source) > 256 for source in sources):
            raise ValueError("required_event_sources contains an invalid source")
        self.cloudtrail = cloudtrail_client
        self.s3 = s3_client
        self.trail_arn = trail_arn
        self.expected_account_id = expected_account_id
        self.region = region
        self.required_event_sources = sources
        self.max_list_pages = max_list_pages

    def validate_delivery_interval(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
    ) -> dict[str, Any]:
        start = _utc(start_time, "start_time")
        end = _utc(end_time, "end_time")
        if end <= start:
            raise ValueError("end_time must be later than start_time")
        if end - start > _MAX_INTERVAL:
            raise ValueError("requested CloudTrail interval must not exceed 31 days")

        trail = self._describe_trail()
        trail_name = trail["Name"]
        bucket = trail["S3BucketName"]
        key_prefix = (trail.get("S3KeyPrefix") or "").strip("/")
        digest_prefix = "/".join(
            part for part in (
                key_prefix,
                "AWSLogs",
                self.expected_account_id,
                "CloudTrail-Digest",
                self.region,
            ) if part
        ) + "/"
        log_prefix = "/".join(
            part for part in (
                key_prefix,
                "AWSLogs",
                self.expected_account_id,
                "CloudTrail",
                self.region,
            ) if part
        ) + "/"

        self._validate_trail_status(trail, start, end)
        self._validate_event_selectors(trail_name)

        objects = self._list_keys(bucket, digest_prefix)
        expected_filename_prefix = (
            f"{self.expected_account_id}_CloudTrail-Digest_{self.region}_"
            f"{trail_name}_{self.region}_digest_"
        )
        if any(
            key.rsplit("/", 1)[-1].startswith(expected_filename_prefix)
            and "_backfill" in key.rsplit("/", 1)[-1]
            for key in objects
        ):
            raise CloudTrailDigestValidationError("backfill digest files exist for this trail prefix")

        digest_keys: list[tuple[datetime, str]] = []
        for key in objects:
            stamp = _timestamp_from_digest_key(
                key,
                account=self.expected_account_id,
                region=self.region,
                trail_name=trail_name,
            )
            if stamp is not None:
                digest_keys.append((stamp, key))
        digest_keys.sort(key=lambda item: item[0])
        if not digest_keys:
            raise CloudTrailDigestValidationError("no CloudTrail digest files were found for the requested trail")

        candidates = [item for item in digest_keys if item[0] >= end]
        if not candidates:
            raise CloudTrailDigestValidationError("latest CloudTrail digest has not delivered a digest covering requested end")
        # Use the earliest digest at or beyond the requested end. It contains
        # the minimum chain tail necessary to prove the requested interval.
        _head_stamp, head_key = candidates[0]
        chain = self._load_chain(
            bucket=bucket,
            head_key=head_key,
            digest_prefix=digest_prefix,
            trail_name=trail_name,
            requested_start=start,
        )
        self._verify_chain_contiguity(chain, requested_start=start, requested_end=end)

        log_count = 0
        empty_count = 0
        proof_entries = []
        for digest in chain:
            logs = digest.body.get("logFiles")
            if type(logs) is not list or len(logs) > _MAX_LOG_FILES_PER_DIGEST:
                raise CloudTrailDigestValidationError("digest logFiles list is malformed or exceeds its count limit")
            if not logs:
                empty_count += 1
            for entry in logs:
                self._verify_log_file(entry, bucket=bucket, log_prefix=log_prefix)
                log_count += 1
            proof_entries.append({
                "key": digest.key,
                "raw_sha256": hashlib.sha256(digest.raw).hexdigest(),
                "signature_sha256": hashlib.sha256(bytes.fromhex(digest.signature)).hexdigest(),
            })

        proof = {
            "trail_arn": self.trail_arn,
            "account_id": self.expected_account_id,
            "region": self.region,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "digests": proof_entries,
            "log_file_count": log_count,
        }
        proof_bytes = json.dumps(proof, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return {
            "status": "integrity_verified",
            "trail_arn": self.trail_arn,
            "account_id": self.expected_account_id,
            "region": self.region,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "digest_count": len(chain),
            "log_file_count": log_count,
            "empty_digest_count": empty_count,
            "event_completeness": "not_established",
            "negative_effect_assertions_supported": False,
            "proof_sha256": hashlib.sha256(proof_bytes).hexdigest(),
        }

    def _describe_trail(self) -> dict[str, Any]:
        try:
            response = self.cloudtrail.describe_trails(
                trailNameList=[self.trail_arn],
                includeShadowTrails=False,
            )
            trails = response.get("trailList") if type(response) is dict else None
        except Exception:
            raise CloudTrailDigestValidationError("unable to describe CloudTrail trail") from None
        if type(trails) is not list:
            raise CloudTrailDigestValidationError("CloudTrail describe_trails response is malformed")
        matches = [
            trail for trail in trails
            if type(trail) is dict and trail.get("TrailARN") == self.trail_arn
        ]
        if len(matches) != 1:
            raise CloudTrailDigestValidationError("configured CloudTrail trail ARN was not uniquely found")
        trail = matches[0]
        if trail.get("LogFileValidationEnabled") is not True:
            raise CloudTrailDigestValidationError("CloudTrail log-file validation is not enabled")
        if trail.get("S3BucketName") is None or type(trail.get("Name")) is not str:
            raise CloudTrailDigestValidationError("CloudTrail trail destination is incomplete")
        if trail.get("HomeRegion") not in {None, self.region}:
            raise CloudTrailDigestValidationError("CloudTrail trail home region does not match")
        arn_parts = self.trail_arn.split(":")
        if len(arn_parts) < 6 or arn_parts[4] != self.expected_account_id:
            raise CloudTrailDigestValidationError("CloudTrail trail ARN account does not match expected account")
        if arn_parts[2] != "cloudtrail" or arn_parts[3] not in {"", self.region}:
            raise CloudTrailDigestValidationError("CloudTrail trail ARN service or region is invalid")
        return trail

    def _validate_trail_status(
        self,
        trail: dict[str, Any],
        start: datetime,
        end: datetime,
    ) -> None:
        try:
            status = self.cloudtrail.get_trail_status(Name=self.trail_arn)
        except Exception:
            raise CloudTrailDigestValidationError("unable to get CloudTrail trail status") from None
        if type(status) is not dict:
            raise CloudTrailDigestValidationError("CloudTrail trail status response is malformed")
        if status.get("IsLogging") is not True:
            raise CloudTrailDigestValidationError("CloudTrail trail is not actively logging")
        started = status.get("StartLoggingTime")
        if started is None or not isinstance(started, datetime) or started.tzinfo is None:
            raise CloudTrailDigestValidationError("CloudTrail logging start time is unavailable")
        if started.astimezone(timezone.utc) > start:
            raise CloudTrailDigestValidationError("CloudTrail logging began after the requested interval")
        stopped = status.get("StopLoggingTime")
        if stopped is not None and isinstance(stopped, datetime) and stopped.tzinfo is not None:
            if stopped.astimezone(timezone.utc) < end:
                raise CloudTrailDigestValidationError("CloudTrail trail stopped before requested interval ended")
        if status.get("LatestDeliveryError"):
            raise CloudTrailDigestValidationError("CloudTrail log delivery has a reported error")
        if status.get("LatestDigestDeliveryError"):
            raise CloudTrailDigestValidationError("CloudTrail digest delivery has a reported error")
        latest_digest = status.get("LatestDigestDeliveryTime")
        if not isinstance(latest_digest, datetime) or latest_digest.tzinfo is None:
            raise CloudTrailDigestValidationError("CloudTrail has not delivered a digest covering requested end")
        if latest_digest.astimezone(timezone.utc) < end:
            raise CloudTrailDigestValidationError("CloudTrail has not delivered a digest covering requested end")

    def _validate_event_selectors(self, trail_name: str) -> None:
        try:
            response = self.cloudtrail.get_event_selectors(TrailName=self.trail_arn)
        except Exception:
            raise CloudTrailDigestValidationError("unable to retrieve CloudTrail event selectors") from None
        if type(response) is not dict:
            raise CloudTrailDigestValidationError("CloudTrail event selector response is malformed")
        advanced = response.get("AdvancedEventSelectors") or []
        if type(advanced) is not list:
            raise CloudTrailDigestValidationError("CloudTrail advanced event selectors are malformed")
        if advanced:
            raise CloudTrailDigestValidationError("advanced event selectors are not accepted by this completeness profile")
        selectors = response.get("EventSelectors") or []
        if type(selectors) is not list or not selectors:
            raise CloudTrailDigestValidationError("CloudTrail event selectors do not include management write events")
        for selector in selectors:
            if type(selector) is not dict:
                raise CloudTrailDigestValidationError("CloudTrail event selector is malformed")
            if selector.get("ReadWriteType") != "All" or selector.get("IncludeManagementEvents") is not True:
                raise CloudTrailDigestValidationError("CloudTrail event selectors do not include management write events")
            excluded = selector.get("ExcludeManagementEventSources") or []
            if type(excluded) is not list:
                raise CloudTrailDigestValidationError("CloudTrail excluded event-source list is malformed")
            for source in self.required_event_sources:
                if source in excluded:
                    raise CloudTrailDigestValidationError(
                        "CloudTrail event selectors do not include management write events for a required source"
                    )

    def _list_keys(self, bucket: str, prefix: str) -> list[str]:
        keys: list[str] = []
        token = None
        for _ in range(self.max_list_pages):
            kwargs = {"Bucket": bucket, "Prefix": prefix}
            if token is not None:
                kwargs["ContinuationToken"] = token
            try:
                response = self.s3.list_objects_v2(**kwargs)
            except Exception:
                raise CloudTrailDigestValidationError("unable to list CloudTrail digest objects") from None
            if type(response) is not dict:
                raise CloudTrailDigestValidationError("S3 list_objects_v2 response is malformed")
            contents = response.get("Contents") or []
            if type(contents) is not list:
                raise CloudTrailDigestValidationError("S3 object listing contents are malformed")
            for item in contents:
                if type(item) is not dict or type(item.get("Key")) is not str:
                    raise CloudTrailDigestValidationError("S3 object listing contains an invalid key")
                keys.append(item["Key"])
            if response.get("IsTruncated") is not True:
                return keys
            token = response.get("NextContinuationToken")
            if type(token) is not str or not token:
                raise CloudTrailDigestValidationError("S3 object listing pagination token is missing")
        raise CloudTrailDigestValidationError("CloudTrail digest object listing exceeded its page limit")

    def _load_chain(
        self,
        *,
        bucket: str,
        head_key: str,
        digest_prefix: str,
        trail_name: str,
        requested_start: datetime,
    ) -> list[_Digest]:
        reverse_chain: list[_Digest] = []
        seen: set[str] = set()
        key = head_key
        expected_child: _Digest | None = None
        for _ in range(self.max_list_pages):
            if key in seen:
                raise CloudTrailDigestValidationError("CloudTrail digest chain contains a cycle")
            seen.add(key)
            if not key.startswith(digest_prefix):
                raise CloudTrailDigestValidationError("previous CloudTrail digest object is outside the trail prefix")
            try:
                current = self._load_digest(
                    bucket=bucket,
                    key=key,
                    trail_name=trail_name,
                )
            except CloudTrailDigestValidationError as exc:
                if key != head_key and "object is missing or unreadable" in str(exc):
                    raise CloudTrailDigestValidationError(
                        "previous CloudTrail digest object is missing or unreadable"
                    ) from None
                raise
            reverse_chain.append(current)
            if expected_child is not None:
                previous_hash = hashlib.sha256(current.raw).hexdigest()
                child_body = expected_child.body
                if child_body.get("previousDigestS3Bucket") != bucket:
                    raise CloudTrailDigestValidationError("previous CloudTrail digest bucket does not match")
                if child_body.get("previousDigestS3Object") != current.key:
                    raise CloudTrailDigestValidationError("previous CloudTrail digest object link does not match")
                if child_body.get("previousDigestHashAlgorithm") != "SHA-256":
                    raise CloudTrailDigestValidationError("previous CloudTrail digest hash algorithm is unsupported")
                if child_body.get("previousDigestHashValue") != previous_hash:
                    raise CloudTrailDigestValidationError("previous CloudTrail digest hash verification failed")
                if child_body.get("previousDigestSignature") != current.signature:
                    raise CloudTrailDigestValidationError("previous CloudTrail digest signature link does not match")
            if current.start <= requested_start:
                return list(reversed(reverse_chain))
            previous_key = current.body.get("previousDigestS3Object")
            previous_bucket = current.body.get("previousDigestS3Bucket")
            previous_signature = current.body.get("previousDigestSignature")
            previous_hash = current.body.get("previousDigestHashValue")
            if not previous_key or not previous_bucket or not previous_signature or not previous_hash:
                raise CloudTrailDigestValidationError("CloudTrail digest chain does not reach the requested start")
            if previous_bucket != bucket:
                raise CloudTrailDigestValidationError("previous CloudTrail digest bucket does not match")
            if type(previous_key) is not str:
                raise CloudTrailDigestValidationError("previous CloudTrail digest object link is malformed")
            expected_child = current
            key = previous_key
        raise CloudTrailDigestValidationError("CloudTrail digest chain exceeded its maximum depth")

    def _load_digest(self, *, bucket: str, key: str, trail_name: str) -> _Digest:
        try:
            response = self.s3.get_object(Bucket=bucket, Key=key)
            compressed = _read_body(
                response,
                limit=_MAX_DIGEST_COMPRESSED_BYTES,
                label="CloudTrail digest",
            )
            raw = _bounded_gzip(
                compressed,
                compressed_limit=_MAX_DIGEST_COMPRESSED_BYTES,
                output_limit=_MAX_DIGEST_BYTES,
                label="CloudTrail digest",
            )
            body = _strict_json(raw, "CloudTrail digest")
            metadata = self.s3.head_object(Bucket=bucket, Key=key).get("Metadata", {})
        except CloudTrailDigestValidationError:
            raise
        except Exception:
            raise CloudTrailDigestValidationError("CloudTrail digest object is missing or unreadable") from None
        if type(metadata) is not dict or type(metadata.get("signature")) is not str:
            raise CloudTrailDigestValidationError("CloudTrail digest detached signature is missing")
        signature = metadata["signature"]
        try:
            signature_bytes = bytes.fromhex(signature)
        except ValueError:
            raise CloudTrailDigestValidationError("CloudTrail digest detached signature is malformed") from None
        if len(signature_bytes) < 128 or len(signature_bytes) > 2048:
            raise CloudTrailDigestValidationError("CloudTrail digest detached signature length is invalid")

        if body.get("awsAccountId") != self.expected_account_id:
            raise CloudTrailDigestValidationError("CloudTrail digest account does not match")
        if body.get("digestS3Bucket") != bucket or body.get("digestS3Object") != key:
            raise CloudTrailDigestValidationError("CloudTrail digest object identity does not match its contents")
        if body.get("digestSignatureAlgorithm") != "SHA256withRSA":
            raise CloudTrailDigestValidationError("CloudTrail digest signature algorithm is unsupported")
        fingerprint = body.get("digestPublicKeyFingerprint")
        if type(fingerprint) is not str or not _FINGERPRINT.fullmatch(fingerprint):
            raise CloudTrailDigestValidationError("CloudTrail digest public-key fingerprint is malformed")
        start = _parse_time(body.get("digestStartTime"), "CloudTrail digest start")
        end = _parse_time(body.get("digestEndTime"), "CloudTrail digest end")
        if end <= start:
            raise CloudTrailDigestValidationError("CloudTrail digest interval is invalid")
        filename_time = _timestamp_from_digest_key(
            key,
            account=self.expected_account_id,
            region=self.region,
            trail_name=trail_name,
        )
        if filename_time != end:
            raise CloudTrailDigestValidationError("digest filename timestamp does not match signed digest body")
        public_key = self._get_public_key(fingerprint, end)
        signature_payload = (
            f"{body['digestEndTime']}\n"
            f"{body['digestS3Bucket']}/{body['digestS3Object']}\n"
            f"{hashlib.sha256(raw).hexdigest()}\n"
            f"{body.get('previousDigestSignature') or ''}"
        ).encode("utf-8")
        try:
            public_key.verify(
                signature_bytes,
                signature_payload,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        except Exception:
            raise CloudTrailDigestValidationError("CloudTrail digest signature verification failed") from None
        return _Digest(
            key=key,
            raw=raw,
            body=body,
            signature=signature,
            start=start,
            end=end,
        )

    def _get_public_key(self, fingerprint: str, digest_end: datetime):
        start_time = digest_end - timedelta(days=7)
        end_time = digest_end + timedelta(minutes=1)
        token = None
        for _ in range(_MAX_PUBLIC_KEY_PAGES):
            kwargs = {"StartTime": start_time, "EndTime": end_time}
            if token is not None:
                kwargs["NextToken"] = token
            try:
                response = self.cloudtrail.list_public_keys(**kwargs)
            except Exception:
                raise CloudTrailDigestValidationError("unable to retrieve CloudTrail signing public keys") from None
            keys = response.get("PublicKeyList") if type(response) is dict else None
            if type(keys) is not list:
                raise CloudTrailDigestValidationError("CloudTrail public-key response is malformed")
            for item in keys:
                if type(item) is not dict or item.get("Fingerprint") != fingerprint:
                    continue
                value = item.get("Value")
                validity_start = item.get("ValidityStartTime")
                validity_end = item.get("ValidityEndTime")
                if type(value) is not bytes:
                    raise CloudTrailDigestValidationError("CloudTrail signing public key is malformed")
                if not isinstance(validity_start, datetime) or not isinstance(validity_end, datetime):
                    raise CloudTrailDigestValidationError("CloudTrail signing public-key validity is malformed")
                if not (validity_start.astimezone(timezone.utc) <= digest_end <= validity_end.astimezone(timezone.utc)):
                    raise CloudTrailDigestValidationError("CloudTrail signing public key is outside its validity period")
                try:
                    public_key = serialization.load_der_public_key(value)
                except Exception:
                    raise CloudTrailDigestValidationError("CloudTrail signing public key DER is invalid") from None
                if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 2048:
                    raise CloudTrailDigestValidationError("CloudTrail signing public key must be RSA 2048-bit or stronger")
                return public_key
            token = response.get("NextToken")
            if not token:
                break
        raise CloudTrailDigestValidationError("no signing public keys match the digest fingerprint")

    def _verify_chain_contiguity(
        self,
        chain: list[_Digest],
        *,
        requested_start: datetime,
        requested_end: datetime,
    ) -> None:
        if not chain:
            raise CloudTrailDigestValidationError("CloudTrail digest chain is empty")
        for previous, current in zip(chain, chain[1:]):
            if previous.end != current.start:
                raise CloudTrailDigestValidationError("CloudTrail digest chain has a gap or overlap")
        if chain[0].start > requested_start or chain[-1].end < requested_end:
            raise CloudTrailDigestValidationError("CloudTrail digest chain does not cover the requested interval")

    def _verify_log_file(self, entry: Any, *, bucket: str, log_prefix: str) -> None:
        if type(entry) is not dict:
            raise CloudTrailDigestValidationError("CloudTrail digest log-file entry is malformed")
        log_bucket = entry.get("s3Bucket")
        key = entry.get("s3Object")
        hash_value = entry.get("hashValue")
        algorithm = entry.get("hashAlgorithm")
        if log_bucket != bucket or type(key) is not str or not key.startswith(log_prefix):
            raise CloudTrailDigestValidationError("CloudTrail log file bucket or object prefix does not match")
        if algorithm != "SHA-256" or type(hash_value) is not str or not _SHA256.fullmatch(hash_value):
            raise CloudTrailDigestValidationError("CloudTrail log-file SHA-256 metadata is invalid")
        try:
            response = self.s3.get_object(Bucket=bucket, Key=key)
            compressed = _read_body(
                response,
                limit=_MAX_LOG_COMPRESSED_BYTES,
                label="CloudTrail log file",
            )
        except Exception:
            raise CloudTrailDigestValidationError("CloudTrail referenced log file is missing or unreadable") from None
        raw = _bounded_gzip(
            compressed,
            compressed_limit=_MAX_LOG_COMPRESSED_BYTES,
            output_limit=_MAX_LOG_BYTES,
            label="CloudTrail log file",
        )
        if hashlib.sha256(raw).hexdigest() != hash_value:
            raise CloudTrailDigestValidationError("CloudTrail log-file SHA-256 verification failed")
        _strict_json(raw, "CloudTrail log file")
