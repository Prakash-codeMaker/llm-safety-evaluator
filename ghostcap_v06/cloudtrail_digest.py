"""Fail-closed validation of delivered AWS CloudTrail digest chains.

This module validates the integrity of CloudTrail digest files and every log
file they reference for a bounded delivery-time interval. It deliberately
does not claim that no later backfill or delayed event will arrive.

The algorithm follows AWS's documented SHA256withRSA digest-signature format,
per-Region ListPublicKeys lookup, previous-digest chaining and uncompressed
log-file hashing.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


_ACCOUNT_ID = re.compile(r"^[0-9]{12}$")
_REGION = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-[0-9]$")
_TRAIL_ARN = re.compile(
    r"^arn:(?P<partition>aws(?:-[a-z0-9-]+)?):cloudtrail:"
    r"(?P<region>[a-z0-9-]+):(?P<account>[0-9]{12}):trail/(?P<name>[A-Za-z0-9_.-]{3,128})$"
)
_HEX_64 = re.compile(r"^[0-9a-fA-F]{64}$")
_DIGEST_FILENAME = re.compile(r"_digest_(?P<stamp>[0-9]{8}T[0-9]{6}Z)\.json\.gz$")

DEFAULT_MAX_DIGEST_FILES = 1000
DEFAULT_MAX_LOG_FILES = 20_000
DEFAULT_MAX_COMPRESSED_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024


class CloudTrailDigestValidationError(RuntimeError):
    """The configured CloudTrail delivery interval cannot be integrity-verified."""


def _utc(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CloudTrailDigestValidationError(f"{field} is not a valid ISO-8601 timestamp") from exc
    else:
        raise CloudTrailDigestValidationError(f"{field} is missing or has an invalid type")
    if parsed.tzinfo is None:
        raise CloudTrailDigestValidationError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _strict_object(raw: bytes, field: str) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise CloudTrailDigestValidationError(f"{field} is not strict UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise CloudTrailDigestValidationError(f"{field} must be a JSON object")
    return parsed


def _read_body(response: Any, *, max_compressed_bytes: int, field: str) -> bytes:
    if not isinstance(response, Mapping):
        raise CloudTrailDigestValidationError(f"{field} response is malformed")
    body = response.get("Body")
    if body is None or not callable(getattr(body, "read", None)):
        raise CloudTrailDigestValidationError(f"{field} response has no readable Body")
    try:
        raw = body.read(max_compressed_bytes + 1)
    except Exception as exc:
        raise CloudTrailDigestValidationError(f"{field} body could not be read") from exc
    finally:
        close = getattr(body, "close", None)
        if callable(close):
            close()
    if not isinstance(raw, bytes) or not raw or len(raw) > max_compressed_bytes:
        raise CloudTrailDigestValidationError(f"{field} compressed body is empty or exceeds the configured limit")
    return raw


def _gunzip_limited(raw: bytes, *, max_uncompressed_bytes: int, field: str) -> bytes:
    output = bytearray()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as stream:
            while True:
                remaining = max_uncompressed_bytes + 1 - len(output)
                if remaining <= 0:
                    raise CloudTrailDigestValidationError(
                        f"{field} uncompressed body exceeds the configured limit"
                    )
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > max_uncompressed_bytes:
                    raise CloudTrailDigestValidationError(
                        f"{field} uncompressed body exceeds the configured limit"
                    )
    except CloudTrailDigestValidationError:
        raise
    except (OSError, EOFError) as exc:
        raise CloudTrailDigestValidationError(f"{field} is not a valid gzip stream") from exc
    return bytes(output)


def _hex(value: Any, field: str, *, minimum_bytes: int = 1) -> bytes:
    if (
        not isinstance(value, str)
        or len(value) % 2 != 0
        or len(value) < minimum_bytes * 2
        or not re.fullmatch(r"[0-9a-fA-F]+", value)
    ):
        raise CloudTrailDigestValidationError(f"{field} must be an even-length hexadecimal value")
    try:
        return bytes.fromhex(value)
    except ValueError as exc:
        raise CloudTrailDigestValidationError(f"{field} is malformed hexadecimal") from exc


class CloudTrailDigestChainValidator:
    """Validate one non-organization, single-Region trail's delivered log chain.

    A successful result proves only integrity of files referenced by the
    validated digest chain for the requested delivery-time interval. It does
    not prove that CloudTrail captured every API event, that late/backfill
    events will never arrive, or that an absent event did not occur.
    """

    def __init__(
        self,
        cloudtrail_client: Any,
        s3_client: Any,
        *,
        trail_arn: str,
        expected_account_id: str,
        region: str,
        required_event_sources: tuple[str, ...],
        max_digest_files: int = DEFAULT_MAX_DIGEST_FILES,
        max_log_files: int = DEFAULT_MAX_LOG_FILES,
        max_compressed_bytes: int = DEFAULT_MAX_COMPRESSED_BYTES,
        max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    ) -> None:
        match = _TRAIL_ARN.fullmatch(trail_arn) if isinstance(trail_arn, str) else None
        if match is None:
            raise ValueError("trail_arn must be a full AWS CloudTrail trail ARN")
        if not _ACCOUNT_ID.fullmatch(expected_account_id):
            raise ValueError("expected_account_id must be a 12-digit AWS account ID")
        if not _REGION.fullmatch(region):
            raise ValueError("region must be a valid AWS Region")
        if match.group("account") != expected_account_id or match.group("region") != region:
            raise ValueError("trail ARN account and Region must match the configured scope")
        if not isinstance(required_event_sources, tuple) or not required_event_sources:
            raise ValueError("required_event_sources must be a non-empty tuple")
        if any(not isinstance(item, str) or not item.strip() for item in required_event_sources):
            raise ValueError("required_event_sources entries must be non-empty strings")
        if len(required_event_sources) != len(set(required_event_sources)):
            raise ValueError("required_event_sources entries must be unique")
        for field, value, minimum, maximum in (
            ("max_digest_files", max_digest_files, 1, 10_000),
            ("max_log_files", max_log_files, 1, 100_000),
            ("max_compressed_bytes", max_compressed_bytes, 1024, 256 * 1024 * 1024),
            ("max_uncompressed_bytes", max_uncompressed_bytes, 1024, 1024 * 1024 * 1024),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
                raise ValueError(f"{field} must be between {minimum} and {maximum}")
        if max_uncompressed_bytes < max_compressed_bytes:
            raise ValueError("max_uncompressed_bytes must be at least max_compressed_bytes")

        for method in ("describe_trails", "get_trail_status", "get_event_selectors", "list_public_keys"):
            if not callable(getattr(cloudtrail_client, method, None)):
                raise TypeError(f"cloudtrail_client must expose {method}")
        for method in ("list_objects_v2", "get_object", "head_object"):
            if not callable(getattr(s3_client, method, None)):
                raise TypeError(f"s3_client must expose {method}")

        client_region = getattr(getattr(cloudtrail_client, "meta", None), "region_name", None)
        if client_region is not None and client_region != region:
            raise ValueError("CloudTrail client Region does not match the configured Region")

        self.cloudtrail = cloudtrail_client
        self.s3 = s3_client
        self.trail_arn = trail_arn
        self.account_id = expected_account_id
        self.region = region
        self.trail_name = match.group("name")
        self.required_event_sources = required_event_sources
        self.max_digest_files = max_digest_files
        self.max_log_files = max_log_files
        self.max_compressed_bytes = max_compressed_bytes
        self.max_uncompressed_bytes = max_uncompressed_bytes

    def _configuration(self, start_time: datetime, end_time: datetime) -> tuple[str, str, datetime]:
        try:
            response = self.cloudtrail.describe_trails(
                trailNameList=[self.trail_arn],
                includeShadowTrails=True,
            )
            trails = response.get("trailList") if isinstance(response, Mapping) else None
            if not isinstance(trails, list):
                raise CloudTrailDigestValidationError("DescribeTrails returned a malformed trailList")
            matches = [
                item for item in trails
                if isinstance(item, Mapping) and item.get("TrailARN") == self.trail_arn
            ]
            if len(matches) != 1:
                raise CloudTrailDigestValidationError("the exact configured trail was not found uniquely")
            trail = matches[0]

            if trail.get("HomeRegion") != self.region or trail.get("IsMultiRegionTrail") is not False:
                raise CloudTrailDigestValidationError(
                    "only a single-Region trail whose home Region matches the observer is supported"
                )
            if trail.get("IsOrganizationTrail") is True:
                raise CloudTrailDigestValidationError("organization trails are not supported by this bounded validator")
            if trail.get("LogFileValidationEnabled") is not True:
                raise CloudTrailDigestValidationError("CloudTrail log-file integrity validation is not enabled")
            if trail.get("IncludeGlobalServiceEvents") is not True:
                raise CloudTrailDigestValidationError("the trail does not include global service events")
            bucket = trail.get("S3BucketName")
            if not isinstance(bucket, str) or not bucket:
                raise CloudTrailDigestValidationError("the configured trail has no S3 destination")
            key_prefix = trail.get("S3KeyPrefix", "")
            if not isinstance(key_prefix, str) or key_prefix.startswith("/") or ".." in key_prefix.split("/"):
                raise CloudTrailDigestValidationError("the trail S3 key prefix is invalid")
            key_prefix = key_prefix.strip("/")
            prefix = f"{key_prefix}/" if key_prefix else ""

            selectors = self.cloudtrail.get_event_selectors(TrailName=self.trail_arn)
            if not isinstance(selectors, Mapping):
                raise CloudTrailDigestValidationError("GetEventSelectors returned a malformed response")
            if selectors.get("AdvancedEventSelectors"):
                raise CloudTrailDigestValidationError(
                    "advanced event selectors are not supported by this bounded verifier"
                )
            event_selectors = selectors.get("EventSelectors")
            if not isinstance(event_selectors, list) or not event_selectors:
                raise CloudTrailDigestValidationError("the trail has no basic event selectors")
            for source in self.required_event_sources:
                covered = False
                for selector in event_selectors:
                    if not isinstance(selector, Mapping):
                        continue
                    if selector.get("IncludeManagementEvents") is not True:
                        continue
                    if selector.get("ReadWriteType") not in ("All", "WriteOnly"):
                        continue
                    excluded = selector.get("ExcludeManagementEventSources", [])
                    if not isinstance(excluded, list):
                        continue
                    if source not in excluded:
                        covered = True
                        break
                if not covered:
                    raise CloudTrailDigestValidationError(
                        f"basic event selectors do not include management write events for {source}"
                    )

            status = self.cloudtrail.get_trail_status(Name=self.trail_arn)
            if not isinstance(status, Mapping) or status.get("IsLogging") is not True:
                raise CloudTrailDigestValidationError("the configured CloudTrail trail is not actively logging")
            if status.get("LatestDeliveryError") or status.get("LatestDigestDeliveryError"):
                raise CloudTrailDigestValidationError("CloudTrail currently reports a log or digest delivery error")
            logging_started = _utc(status.get("StartLoggingTime"), "StartLoggingTime")
            if logging_started > start_time:
                raise CloudTrailDigestValidationError("CloudTrail logging started after the requested delivery interval")
            stopped_at = status.get("StopLoggingTime")
            if stopped_at is not None and _utc(stopped_at, "StopLoggingTime") > start_time:
                raise CloudTrailDigestValidationError("CloudTrail has a stop time inside or after the requested interval")
            latest_digest_delivery = _utc(
                status.get("LatestDigestDeliveryTime"),
                "LatestDigestDeliveryTime",
            )
            if latest_digest_delivery < end_time:
                raise CloudTrailDigestValidationError(
                    "CloudTrail has not delivered a digest through the requested interval end"
                )
        except CloudTrailDigestValidationError:
            raise
        except Exception as exc:
            raise CloudTrailDigestValidationError("CloudTrail trail configuration/status lookup failed") from exc
        return bucket, prefix, latest_digest_delivery

    def _list_digest_keys(self, bucket: str, prefix: str) -> tuple[list[tuple[datetime, str]], list[str]]:
        digest_prefix = f"{prefix}AWSLogs/{self.account_id}/CloudTrail-Digest/{self.region}/"
        standard: list[tuple[datetime, str]] = []
        backfill: list[str] = []
        continuation: str | None = None
        seen: set[str] = set()
        pages = 0
        filename_prefix = (
            f"{self.account_id}_CloudTrail-Digest_{self.region}_"
            f"{self.trail_name}_{self.region}_digest_"
        )
        pattern = re.compile(
            r"^" + re.escape(filename_prefix)
            + r"(?P<stamp>[0-9]{8}T[0-9]{6}Z)(?P<backfill>_backfill)?\.json\.gz$"
        )
        while True:
            if pages >= 1000:
                raise CloudTrailDigestValidationError("S3 digest listing exceeded the page limit")
            request: dict[str, Any] = {"Bucket": bucket, "Prefix": digest_prefix, "MaxKeys": 1000}
            if continuation is not None:
                request["ContinuationToken"] = continuation
            try:
                response = self.s3.list_objects_v2(**request)
            except Exception as exc:
                raise CloudTrailDigestValidationError("could not list the CloudTrail digest prefix") from exc
            if not isinstance(response, Mapping) or not isinstance(response.get("Contents", []), list):
                raise CloudTrailDigestValidationError("S3 digest listing response is malformed")
            for item in response.get("Contents", []):
                if not isinstance(item, Mapping) or not isinstance(item.get("Key"), str):
                    raise CloudTrailDigestValidationError("S3 digest listing contains a malformed object")
                key = item["Key"]
                basename = key.rsplit("/", 1)[-1]
                match = pattern.fullmatch(basename)
                if match is None:
                    continue
                try:
                    stamp = datetime.strptime(match.group("stamp"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                except ValueError as exc:
                    raise CloudTrailDigestValidationError("digest filename contains an invalid timestamp") from exc
                if match.group("backfill"):
                    backfill.append(key)
                else:
                    standard.append((stamp, key))
            pages += 1
            if response.get("IsTruncated") is not True:
                break
            token = response.get("NextContinuationToken")
            if not isinstance(token, str) or not token or token in seen:
                raise CloudTrailDigestValidationError("S3 digest listing pagination token is missing or repeated")
            seen.add(token)
            continuation = token
        if not standard:
            raise CloudTrailDigestValidationError("no standard CloudTrail digest files exist for the configured trail")
        standard.sort(key=lambda item: (item[0], item[1]))
        return standard, backfill

    def _public_keys(
        self,
        start_time: datetime,
        end_time: datetime,
    ) -> dict[str, tuple[rsa.RSAPublicKey, datetime, datetime]]:
        """Load CloudTrail keys together with their authoritative validity window."""
        keys: dict[str, tuple[rsa.RSAPublicKey, datetime, datetime]] = {}
        token: str | None = None
        seen: set[str] = set()
        for _ in range(100):
            request: dict[str, Any] = {"StartTime": start_time, "EndTime": end_time}
            if token is not None:
                request["NextToken"] = token
            try:
                response = self.cloudtrail.list_public_keys(**request)
            except Exception as exc:
                raise CloudTrailDigestValidationError("CloudTrail ListPublicKeys failed") from exc
            if not isinstance(response, Mapping) or not isinstance(response.get("PublicKeyList", []), list):
                raise CloudTrailDigestValidationError("ListPublicKeys returned a malformed PublicKeyList")
            for item in response.get("PublicKeyList", []):
                if not isinstance(item, Mapping):
                    raise CloudTrailDigestValidationError("ListPublicKeys contains a malformed key")
                fingerprint = item.get("Fingerprint")
                value = item.get("Value")
                if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", fingerprint):
                    raise CloudTrailDigestValidationError("CloudTrail public key fingerprint is malformed")
                if not isinstance(value, (bytes, bytearray)) or not value:
                    raise CloudTrailDigestValidationError("CloudTrail public key is not a non-empty binary DER value")
                validity_start = _utc(
                    item.get("ValidityStartTime"),
                    "CloudTrail public key ValidityStartTime",
                )
                validity_end = _utc(
                    item.get("ValidityEndTime"),
                    "CloudTrail public key ValidityEndTime",
                )
                if validity_end <= validity_start:
                    raise CloudTrailDigestValidationError(
                        "CloudTrail public key validity interval is empty or reversed"
                    )
                # CloudTrail ListPublicKeys returns a DER-encoded PKCS#1
                # RSA public key, not an X.509 SubjectPublicKeyInfo wrapper.
                pem = (
                    b"-----BEGIN RSA PUBLIC KEY-----\n"
                    + base64.encodebytes(bytes(value))
                    + b"-----END RSA PUBLIC KEY-----\n"
                )
                try:
                    public_key = serialization.load_pem_public_key(pem)
                except (ValueError, TypeError) as exc:
                    raise CloudTrailDigestValidationError("CloudTrail public key is not valid DER PKCS#1 RSA") from exc
                if not isinstance(public_key, rsa.RSAPublicKey):
                    raise CloudTrailDigestValidationError("CloudTrail digest signing key is not RSA")
                prior = keys.get(fingerprint)
                if prior is not None and (
                    prior[0].public_numbers() != public_key.public_numbers()
                    or prior[1] != validity_start
                    or prior[2] != validity_end
                ):
                    raise CloudTrailDigestValidationError(
                        "CloudTrail returned conflicting key material or validity windows for one fingerprint"
                    )
                keys[fingerprint] = (public_key, validity_start, validity_end)
            next_token = response.get("NextToken")
            if not next_token:
                return keys
            if not isinstance(next_token, str) or next_token in seen:
                raise CloudTrailDigestValidationError("ListPublicKeys pagination token is malformed or repeated")
            seen.add(next_token)
            token = next_token
        raise CloudTrailDigestValidationError("ListPublicKeys pagination exceeded the page limit")

    def _get_gzip_json(self, bucket: str, key: str, *, field: str) -> tuple[dict[str, Any], bytes]:
        try:
            response = self.s3.get_object(Bucket=bucket, Key=key)
        except Exception as exc:
            raise CloudTrailDigestValidationError(f"{field} object is missing or unreadable") from exc
        compressed = _read_body(
            response,
            max_compressed_bytes=self.max_compressed_bytes,
            field=field,
        )
        uncompressed = _gunzip_limited(
            compressed,
            max_uncompressed_bytes=self.max_uncompressed_bytes,
            field=field,
        )
        return _strict_object(uncompressed, field), uncompressed

    def _verify_digest_signature(
        self,
        *,
        digest: Mapping[str, Any],
        raw_digest: bytes,
        bucket: str,
        key: str,
        signature_hex: str,
        public_keys: Mapping[str, Any],
    ) -> None:
        if digest.get("digestS3Bucket") != bucket or digest.get("digestS3Object") != key:
            raise CloudTrailDigestValidationError("digest object was moved from its recorded S3 location")
        if digest.get("awsAccountId") != self.account_id:
            raise CloudTrailDigestValidationError("digest belongs to a different AWS account")
        if digest.get("digestSignatureAlgorithm") != "SHA256withRSA":
            raise CloudTrailDigestValidationError("digest uses an unsupported signature algorithm")
        fingerprint = digest.get("digestPublicKeyFingerprint")
        if not isinstance(fingerprint, str) or fingerprint not in public_keys:
            raise CloudTrailDigestValidationError("the digest signing public-key fingerprint is unavailable")
        public_key, validity_start, validity_end = public_keys[fingerprint]
        digest_end = _utc(digest.get("digestEndTime"), "digestEndTime")
        if not validity_start <= digest_end <= validity_end:
            raise CloudTrailDigestValidationError(
                "the digest signing public key was not valid at digestEndTime"
            )
        previous_signature = digest.get("previousDigestSignature")
        if previous_signature is None:
            previous_signature = ""
        if not isinstance(previous_signature, str):
            raise CloudTrailDigestValidationError("previousDigestSignature is malformed")
        if previous_signature and not re.fullmatch(r"(?:[0-9a-fA-F]{2}){128,}", previous_signature):
            raise CloudTrailDigestValidationError("previousDigestSignature is malformed hexadecimal")
        signature = _hex(signature_hex, "digest signature", minimum_bytes=128)
        digest_hash = hashlib.sha256(raw_digest).hexdigest()
        signing_string = (
            f"{digest.get('digestEndTime')}\n"
            f"{bucket}/{key}\n"
            f"{digest_hash}\n"
            f"{previous_signature}"
        ).encode("utf-8")
        try:
            public_key.verify(
                signature,
                signing_string,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        except InvalidSignature as exc:
            raise CloudTrailDigestValidationError("CloudTrail digest RSA signature verification failed") from exc
        except Exception as exc:
            raise CloudTrailDigestValidationError("CloudTrail digest RSA verification could not be completed") from exc

    def _validate_log_files(
        self,
        digest: Mapping[str, Any],
        *,
        bucket: str,
        log_prefix: str,
        total_log_count: int,
    ) -> int:
        logs = digest.get("logFiles")
        if not isinstance(logs, list):
            raise CloudTrailDigestValidationError("digest logFiles field must be a list")
        count = total_log_count
        for entry in logs:
            count += 1
            if count > self.max_log_files:
                raise CloudTrailDigestValidationError("digest chain exceeds the configured log-file limit")
            if not isinstance(entry, Mapping):
                raise CloudTrailDigestValidationError("digest logFiles contains a malformed entry")
            log_bucket = entry.get("s3Bucket")
            log_key = entry.get("s3Object")
            expected_hash = entry.get("hashValue")
            if log_bucket != bucket or not isinstance(log_key, str) or not log_key.startswith(log_prefix):
                raise CloudTrailDigestValidationError("digest references a log file outside the configured trail scope")
            if entry.get("hashAlgorithm") != "SHA-256" or not isinstance(expected_hash, str) or not _HEX_64.fullmatch(expected_hash):
                raise CloudTrailDigestValidationError("digest log-file hash metadata is unsupported or malformed")
            try:
                response = self.s3.get_object(Bucket=bucket, Key=log_key)
            except Exception as exc:
                raise CloudTrailDigestValidationError("a digest-referenced CloudTrail log file is missing or unreadable") from exc
            compressed = _read_body(
                response,
                max_compressed_bytes=self.max_compressed_bytes,
                field="CloudTrail log file",
            )
            uncompressed = _gunzip_limited(
                compressed,
                max_uncompressed_bytes=self.max_uncompressed_bytes,
                field="CloudTrail log file",
            )
            actual_hash = hashlib.sha256(uncompressed).hexdigest()
            if actual_hash.lower() != expected_hash.lower():
                raise CloudTrailDigestValidationError("a CloudTrail log-file SHA-256 hash does not match its digest")
        return count

    def validate_delivery_interval(
        self,
        *,
        start_time: datetime | str,
        end_time: datetime | str,
    ) -> dict[str, Any]:
        """Validate digest-chain integrity for a bounded delivery-time interval.

        start_time and end_time refer to digest delivery time, not eventTime
        fields inside the CloudTrail log files. A successful report is not a
        run-finalization receipt and does not establish event completeness.
        """
        start = _utc(start_time, "start_time")
        end = _utc(end_time, "end_time")
        if end <= start:
            raise ValueError("end_time must be later than start_time")
        if (end - start).total_seconds() > 31 * 24 * 3600:
            raise ValueError("one validation interval may not exceed 31 days")

        bucket, prefix, latest_digest_delivery = self._configuration(start, end)
        standard, backfill = self._list_digest_keys(bucket, prefix)
        # Backfill digest files form a separate chain. Until this validator
        # verifies that chain too, their presence prevents a complete interval
        # integrity result rather than being silently ignored.
        if backfill:
            raise CloudTrailDigestValidationError(
                "one or more backfill digest files exist for this trail; separate backfill-chain validation is required"
            )
        latest_stamp, latest_key = standard[-1]
        if latest_stamp < end:
            raise CloudTrailDigestValidationError("the latest digest filename does not reach the requested interval end")
        if latest_stamp > latest_digest_delivery:
            raise CloudTrailDigestValidationError("latest digest filename is later than CloudTrail reported latest digest delivery time")

        digest_prefix = f"{prefix}AWSLogs/{self.account_id}/CloudTrail-Digest/{self.region}/"
        log_prefix = f"{prefix}AWSLogs/{self.account_id}/CloudTrail/{self.region}/"
        public_keys = self._public_keys(start, latest_stamp)
        if not public_keys:
            raise CloudTrailDigestValidationError("CloudTrail returned no signing public keys for the interval")

        try:
            head = self.s3.head_object(Bucket=bucket, Key=latest_key)
        except Exception as exc:
            raise CloudTrailDigestValidationError("latest digest signature metadata is unavailable") from exc
        metadata = head.get("Metadata") if isinstance(head, Mapping) else None
        if not isinstance(metadata, Mapping):
            raise CloudTrailDigestValidationError("latest digest object has no metadata map")
        normalized_metadata = {str(k).lower(): v for k, v in metadata.items()}
        latest_signature = normalized_metadata.get("signature")
        if not isinstance(latest_signature, str):
            raise CloudTrailDigestValidationError("latest digest signature metadata is missing")

        current_key = latest_key
        current_signature: str | None = latest_signature
        expected_child_start: datetime | None = None
        visited: set[str] = set()
        digest_count = 0
        log_count = 0
        empty_digest_count = 0
        used_signing_keys: dict[str, dict[str, str]] = {}
        earliest_start: datetime | None = None
        latest_end: datetime | None = None

        while True:
            if current_key in visited:
                raise CloudTrailDigestValidationError("CloudTrail digest chain contains a cycle")
            if digest_count >= self.max_digest_files:
                raise CloudTrailDigestValidationError("CloudTrail digest chain exceeds the configured limit")
            if not current_key.startswith(digest_prefix):
                raise CloudTrailDigestValidationError("previous digest points outside the configured account/Region prefix")
            visited.add(current_key)
            digest, raw_digest = self._get_gzip_json(bucket, current_key, field="CloudTrail digest")
            if digest.get("digestS3Bucket") != bucket or digest.get("digestS3Object") != current_key:
                raise CloudTrailDigestValidationError("digest object was moved from its recorded S3 location")
            digest_start = _utc(digest.get("digestStartTime"), "digestStartTime")
            digest_end = _utc(digest.get("digestEndTime"), "digestEndTime")
            filename_match = _DIGEST_FILENAME.search(current_key.rsplit("/", 1)[-1])
            if filename_match is None:
                raise CloudTrailDigestValidationError("digest object key has an invalid filename")
            filename_end = datetime.strptime(filename_match.group("stamp"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            if filename_end != digest_end:
                raise CloudTrailDigestValidationError("digest filename timestamp does not match digestEndTime")
            if digest_end <= digest_start:
                raise CloudTrailDigestValidationError("digest delivery interval is empty or reversed")
            if expected_child_start is not None and digest_end != expected_child_start:
                raise CloudTrailDigestValidationError("CloudTrail digest chain has a delivery-time gap or overlap")
            self._verify_digest_signature(
                digest=digest,
                raw_digest=raw_digest,
                bucket=bucket,
                key=current_key,
                signature_hex=current_signature or "",
                public_keys=public_keys,
            )
            signing_fingerprint = digest["digestPublicKeyFingerprint"]
            _, key_valid_from, key_valid_until = public_keys[signing_fingerprint]
            used_signing_keys[signing_fingerprint] = {
                "validity_start_time": key_valid_from.isoformat(),
                "validity_end_time": key_valid_until.isoformat(),
            }
            log_files = digest.get("logFiles")
            if not isinstance(log_files, list):
                raise CloudTrailDigestValidationError("digest logFiles field must be a list")
            if not log_files:
                empty_digest_count += 1
            log_count = self._validate_log_files(
                digest,
                bucket=bucket,
                log_prefix=log_prefix,
                total_log_count=log_count,
            )
            digest_count += 1
            earliest_start = digest_start if earliest_start is None or digest_start < earliest_start else earliest_start
            latest_end = digest_end if latest_end is None or digest_end > latest_end else latest_end

            if digest_start <= start:
                if digest_end < start:
                    raise CloudTrailDigestValidationError("validated digest chain does not cover the requested interval start")
                break

            previous_bucket = digest.get("previousDigestS3Bucket")
            previous_key = digest.get("previousDigestS3Object")
            previous_hash = digest.get("previousDigestHashValue")
            previous_algorithm = digest.get("previousDigestHashAlgorithm")
            previous_signature = digest.get("previousDigestSignature")
            if not all(isinstance(value, str) and value for value in (
                previous_bucket, previous_key, previous_hash, previous_algorithm, previous_signature
            )):
                raise CloudTrailDigestValidationError("digest chain ended before covering the requested interval")
            if previous_bucket != bucket or not previous_key.startswith(digest_prefix):
                raise CloudTrailDigestValidationError("previous digest pointer is outside the configured trail bucket/prefix")
            if previous_algorithm != "SHA-256" or not _HEX_64.fullmatch(previous_hash):
                raise CloudTrailDigestValidationError("previous digest hash metadata is unsupported or malformed")
            previous, previous_raw = self._get_gzip_json(bucket, previous_key, field="previous CloudTrail digest")
            if hashlib.sha256(previous_raw).hexdigest().lower() != previous_hash.lower():
                raise CloudTrailDigestValidationError("previous digest SHA-256 does not match the child digest link")
            current_key = previous_key
            current_signature = previous_signature
            expected_child_start = digest_start

        report = {
            "status": "integrity_verified",
            "source": "AWS CloudTrail signed digest chain",
            "trail_arn": self.trail_arn,
            "account_id": self.account_id,
            "region": self.region,
            "delivery_interval": {
                "start_time": start.isoformat(),
                "end_time": end.isoformat(),
            },
            "validated_delivery_interval": {
                "start_time": earliest_start.isoformat() if earliest_start else None,
                "end_time": latest_end.isoformat() if latest_end else None,
            },
            "latest_digest_delivery_time": latest_digest_delivery.isoformat(),
            "digest_count": digest_count,
            "log_file_count": log_count,
            "empty_digest_count": empty_digest_count,
            "digest_head_s3_object": latest_key,
            "digest_signing_keys": [
                {
                    "fingerprint": fingerprint,
                    **validity,
                }
                for fingerprint, validity in sorted(used_signing_keys.items())
            ],
            "event_completeness": "not_established",
            "negative_effect_assertions_supported": False,
            "limitations": [
                "this report covers only digest-referenced log files delivered by the configured single-Region trail",
                "delivery_time is not the eventTime interval inside the log files",
                "CloudTrail event completeness and future late/backfill delivery are not established",
                "a successful integrity check cannot prove that an absent event did not occur",
            ],
        }
        report["proof_sha256"] = hashlib.sha256(
            json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        return report
