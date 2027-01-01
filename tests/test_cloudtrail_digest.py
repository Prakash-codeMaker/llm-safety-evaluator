"""Tests for bounded CloudTrail signed digest-chain validation."""
from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
import unittest
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ghostcap_v06.cloudtrail_digest import (
    CloudTrailDigestChainValidator,
    CloudTrailDigestValidationError,
)


ACCOUNT = "123456789012"
REGION = "us-east-1"
TRAIL_NAME = "ghostcap-integrity"
TRAIL_ARN = f"arn:aws:cloudtrail:{REGION}:{ACCOUNT}:trail/{TRAIL_NAME}"
BUCKET = "ghostcap-cloudtrail-delivery"
PREFIX = "audit"
FINGERPRINT = "a" * 32
T0 = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
TRAIL_DIGEST_PREFIX = f"{PREFIX}/AWSLogs/{ACCOUNT}/CloudTrail-Digest/{REGION}/"
TRAIL_LOG_PREFIX = f"{PREFIX}/AWSLogs/{ACCOUNT}/CloudTrail/{REGION}/"


def stamp(value):
    return value.strftime("%Y%m%dT%H%M%SZ")


def iso(value):
    return value.isoformat().replace("+00:00", "Z")


class FakeCloudTrail:
    def __init__(self, public_key_der):
        self.public_key_der = public_key_der
        self.trail = {
            "Name": TRAIL_NAME,
            "S3BucketName": BUCKET,
            "S3KeyPrefix": PREFIX,
            "IncludeGlobalServiceEvents": True,
            "IsMultiRegionTrail": False,
            "HomeRegion": REGION,
            "TrailARN": TRAIL_ARN,
            "LogFileValidationEnabled": True,
            "IsOrganizationTrail": False,
        }
        self.status = {
            "IsLogging": True,
            "StartLoggingTime": T0 - timedelta(days=1),
            "StopLoggingTime": None,
            "LatestDeliveryError": None,
            "LatestDigestDeliveryError": None,
            "LatestDigestDeliveryTime": T0 + timedelta(hours=2, minutes=10),
        }
        self.selectors = {
            "EventSelectors": [{
                "ReadWriteType": "All",
                "IncludeManagementEvents": True,
                "ExcludeManagementEventSources": [],
                "DataResources": [],
                "ExcludeManagementEventSources": [],
            }],
            "AdvancedEventSelectors": [],
        }
        self.public_key_validity_start = T0 - timedelta(days=1)
        self.public_key_validity_end = T0 + timedelta(days=5)
        self.additional_public_keys = []
        self.calls = []

    def describe_trails(self, **kwargs):
        self.calls.append(("describe_trails", kwargs))
        return {"trailList": [copy.deepcopy(self.trail)]}

    def get_trail_status(self, **kwargs):
        self.calls.append(("get_trail_status", kwargs))
        return copy.deepcopy(self.status)

    def get_event_selectors(self, **kwargs):
        self.calls.append(("get_event_selectors", kwargs))
        return copy.deepcopy(self.selectors)

    def list_public_keys(self, **kwargs):
        self.calls.append(("list_public_keys", kwargs))
        return {
            "PublicKeyList": [{
                "Fingerprint": FINGERPRINT,
                "Value": self.public_key_der,
                "ValidityStartTime": self.public_key_validity_start,
                "ValidityEndTime": self.public_key_validity_end,
            }] + copy.deepcopy(self.additional_public_keys)
        }


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.metadata = {}
        self.list_keys = []
        self.calls = []

    def add_object(self, key, raw_or_compressed, *, signature=None, algorithm=None):
        self.objects[key] = bytes(raw_or_compressed)
        if signature is not None:
            self.metadata[key] = {
                "signature": signature,
            }

    def list_objects_v2(self, **kwargs):
        self.calls.append(("list_objects_v2", kwargs))
        prefix = kwargs["Prefix"]
        return {
            "Contents": [{"Key": key} for key in self.list_keys if key.startswith(prefix)],
            "IsTruncated": False,
        }

    def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        key = kwargs["Key"]
        if key not in self.objects:
            raise RuntimeError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[key])}

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        key = kwargs["Key"]
        if key not in self.metadata:
            raise RuntimeError("NoSuchKey")
        return {"Metadata": dict(self.metadata[key])}


class CloudTrailDigestChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public_key_der = cls.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.PKCS1,
        )
        alternate_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.alternate_public_key_der = alternate_key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.PKCS1,
        )

    def setUp(self):
        self.cloudtrail = FakeCloudTrail(self.public_key_der)
        self.s3 = FakeS3()
        self.validator = self.make_validator()
        self._build_two_digest_chain()

    def make_validator(self, **kwargs):
        return CloudTrailDigestChainValidator(
            self.cloudtrail,
            self.s3,
            trail_arn=TRAIL_ARN,
            expected_account_id=ACCOUNT,
            region=REGION,
            required_event_sources=("iam.amazonaws.com",),
            **kwargs,
        )

    def digest_key(self, end_time):
        return (
            f"{TRAIL_DIGEST_PREFIX}{ACCOUNT}_CloudTrail-Digest_{REGION}_"
            f"{TRAIL_NAME}_{REGION}_digest_{stamp(end_time)}.json.gz"
        )

    def log_key(self, name):
        return f"{TRAIL_LOG_PREFIX}{name}.json.gz"

    def _sign_digest(self, value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        signature_payload = (
            f"{value['digestEndTime']}\n"
            f"{value['digestS3Bucket']}/{value['digestS3Object']}\n"
            f"{hashlib.sha256(raw).hexdigest()}\n"
            f"{value.get('previousDigestSignature') or ''}"
        ).encode("utf-8")
        signature = self.private_key.sign(
            signature_payload,
            padding.PKCS1v15(),
            hashes.SHA256(),
        ).hex()
        return raw, signature

    def _base_digest(self, start, end, key, log_files):
        return {
            "awsAccountId": ACCOUNT,
            "digestStartTime": iso(start),
            "digestEndTime": iso(end),
            "digestS3Bucket": BUCKET,
            "digestS3Object": key,
            "digestPublicKeyFingerprint": FINGERPRINT,
            "digestSignatureAlgorithm": "SHA256withRSA",
            "previousDigestS3Bucket": None,
            "previousDigestS3Object": None,
            "previousDigestHashValue": None,
            "previousDigestHashAlgorithm": None,
            "previousDigestSignature": None,
            "logFiles": log_files,
        }

    def _add_digest(self, digest, *, detached_signature=False):
        raw, signature = self._sign_digest(digest)
        compressed = gzip.compress(raw)
        key = digest["digestS3Object"]
        self.s3.add_object(
            key,
            compressed,
            signature=signature if detached_signature else None,
            algorithm="SHA256withRSA",
        )
        self.s3.list_keys.append(key)
        return raw, signature

    def _build_two_digest_chain(self, *, empty=False, gap=False):
        first_start = T0
        first_end = T0 + timedelta(hours=1)
        second_start = first_end + (timedelta(minutes=5) if gap else timedelta(0))
        second_end = T0 + timedelta(hours=2)

        first_log_raw = b'{"Records":[{"eventName":"CreateRole"}]}'
        second_log_raw = b'{"Records":[{"eventName":"UpdateRole"}]}'
        first_log_key = self.log_key("first")
        second_log_key = self.log_key("second")
        self.s3.add_object(first_log_key, gzip.compress(first_log_raw))
        self.s3.add_object(second_log_key, gzip.compress(second_log_raw))

        first_logs = [] if empty else [{
            "s3Bucket": BUCKET,
            "s3Object": first_log_key,
            "hashValue": hashlib.sha256(first_log_raw).hexdigest(),
            "hashAlgorithm": "SHA-256",
        }]
        second_logs = [] if empty else [{
            "s3Bucket": BUCKET,
            "s3Object": second_log_key,
            "hashValue": hashlib.sha256(second_log_raw).hexdigest(),
            "hashAlgorithm": "SHA-256",
        }]

        first_key = self.digest_key(first_end)
        first = self._base_digest(first_start, first_end, first_key, first_logs)
        first_raw, first_signature = self._add_digest(first, detached_signature=True)

        second_key = self.digest_key(second_end)
        second = self._base_digest(second_start, second_end, second_key, second_logs)
        second.update({
            "previousDigestS3Bucket": BUCKET,
            "previousDigestS3Object": first_key,
            "previousDigestHashValue": hashlib.sha256(first_raw).hexdigest(),
            "previousDigestHashAlgorithm": "SHA-256",
            "previousDigestSignature": first_signature,
        })
        _, _ = self._add_digest(second, detached_signature=True)
        self.head_key = second_key

    def validate(self):
        return self.validator.validate_delivery_interval(
            start_time=T0 + timedelta(minutes=30),
            end_time=T0 + timedelta(hours=1, minutes=30),
        )

    def test_valid_chain_and_referenced_logs_are_verified(self):
        report = self.validate()
        self.assertEqual(report["status"], "integrity_verified")
        self.assertEqual(report["digest_count"], 2)
        self.assertEqual(report["log_file_count"], 2)
        self.assertEqual(report["event_completeness"], "not_established")
        self.assertFalse(report["negative_effect_assertions_supported"])
        self.assertEqual(
            report["digest_signing_keys"],
            [{
                "fingerprint": FINGERPRINT,
                "validity_start_time": (T0 - timedelta(days=1)).isoformat(),
                "validity_end_time": (T0 + timedelta(days=5)).isoformat(),
            }],
        )
        self.assertRegex(report["proof_sha256"], r"^[0-9a-f]{64}$")

    def test_digest_signing_key_must_be_valid_at_each_digest_end_time(self):
        self.cloudtrail.public_key_validity_end = T0 + timedelta(hours=2) - timedelta(seconds=1)
        with self.assertRaisesRegex(
            CloudTrailDigestValidationError,
            "not valid at digestEndTime",
        ):
            self.validate()

    def test_digest_signing_key_must_already_be_valid_for_previous_digest(self):
        self.cloudtrail.public_key_validity_start = T0 + timedelta(hours=1, seconds=1)
        with self.assertRaisesRegex(
            CloudTrailDigestValidationError,
            "not valid at digestEndTime",
        ):
            self.validate()

    def test_malformed_public_key_validity_window_fails_closed(self):
        self.cloudtrail.public_key_validity_end = self.cloudtrail.public_key_validity_start
        with self.assertRaisesRegex(
            CloudTrailDigestValidationError,
            "validity interval is empty or reversed",
        ):
            self.validate()

    def test_overlapping_public_key_validity_windows_are_resolved_by_fingerprint(self):
        self.cloudtrail.additional_public_keys = [{
            "Fingerprint": "b" * 32,
            "Value": self.alternate_public_key_der,
            "ValidityStartTime": T0 - timedelta(days=2),
            "ValidityEndTime": T0 + timedelta(days=6),
        }]
        report = self.validate()
        self.assertEqual(
            [item["fingerprint"] for item in report["digest_signing_keys"]],
            [FINGERPRINT],
        )

    def test_duplicate_fingerprint_with_conflicting_validity_fails_closed(self):
        self.cloudtrail.additional_public_keys = [{
            "Fingerprint": FINGERPRINT,
            "Value": self.public_key_der,
            "ValidityStartTime": T0 - timedelta(days=2),
            "ValidityEndTime": T0 + timedelta(days=6),
        }]
        with self.assertRaisesRegex(
            CloudTrailDigestValidationError,
            "conflicting key material or validity windows",
        ):
            self.validate()

    def test_empty_digests_are_valid_integrity_evidence_not_absence_proof(self):
        self.s3 = FakeS3()
        self.validator = self.make_validator()
        self._build_two_digest_chain(empty=True)
        report = self.validate()
        self.assertEqual(report["empty_digest_count"], 2)
        self.assertEqual(report["log_file_count"], 0)
        self.assertFalse(report["negative_effect_assertions_supported"])

    def test_invalid_current_digest_signature_fails_closed(self):
        self.s3.metadata[self.head_key]["signature"] = "00" * 256
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "signature verification failed"):
            self.validate()

    def test_tampered_log_file_fails_closed(self):
        key = self.log_key("second")
        self.s3.objects[key] = gzip.compress(b'{"Records":[{"eventName":"DeleteRole"}]}')
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "log-file SHA-256"):
            self.validate()

    def test_missing_referenced_log_file_fails_closed(self):
        del self.s3.objects[self.log_key("first")]
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "missing or unreadable"):
            self.validate()

    def test_digest_delivery_gap_fails_closed(self):
        self.s3 = FakeS3()
        self.validator = self.make_validator()
        self._build_two_digest_chain(gap=True)
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "gap or overlap"):
            self.validate()

    def test_chain_must_reach_requested_start(self):
        self.s3 = FakeS3()
        self.validator = self.make_validator()
        self._build_two_digest_chain()
        first_key = next(key for key in self.s3.list_keys if "T010000Z" in key)
        del self.s3.objects[first_key]
        self.s3.list_keys = [self.head_key]
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "previous CloudTrail digest object is missing"):
            self.validate()

    def test_digest_filename_timestamp_must_match_signed_digest_body(self):
        original = self.s3.objects[self.head_key]
        digest_raw = gzip.decompress(original)
        digest = json.loads(digest_raw)
        digest["digestEndTime"] = iso(T0 + timedelta(hours=2, minutes=1))
        raw, signature = self._sign_digest(digest)
        self.s3.objects[self.head_key] = gzip.compress(raw)
        self.s3.metadata[self.head_key]["signature"] = signature
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "filename timestamp"):
            self.validate()

    def test_backfill_digest_is_not_silently_ignored(self):
        key = self.head_key.removesuffix(".json.gz") + "_backfill.json.gz"
        self.s3.list_keys.append(key)
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "backfill digest files exist"):
            self.validate()

    def test_advanced_event_selectors_are_not_assumed_complete(self):
        self.cloudtrail.selectors["AdvancedEventSelectors"] = [{"Name": "limited"}]
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "advanced event selectors"):
            self.validate()

    def test_excluded_required_event_source_fails_closed(self):
        self.cloudtrail.selectors["EventSelectors"][0]["ExcludeManagementEventSources"] = [
            "iam.amazonaws.com"
        ]
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "do not include management write"):
            self.validate()

    def test_disabled_log_file_validation_fails_closed(self):
        self.cloudtrail.trail["LogFileValidationEnabled"] = False
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "not enabled"):
            self.validate()

    def test_trail_not_logging_fails_closed(self):
        self.cloudtrail.status["IsLogging"] = False
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "not actively logging"):
            self.validate()

    def test_latest_digest_delivery_must_cover_requested_end(self):
        self.cloudtrail.status["LatestDigestDeliveryTime"] = T0 + timedelta(minutes=10)
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "not delivered a digest"):
            self.validate()

    def test_wrong_public_key_fingerprint_fails_closed(self):
        self.cloudtrail.list_public_keys = lambda **kwargs: {"PublicKeyList": []}
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "no signing public keys"):
            self.validate()

    def test_duplicate_json_keys_in_digest_fail_closed(self):
        original = json.dumps(
            {
                "awsAccountId": ACCOUNT,
                "digestStartTime": iso(T0),
                "digestEndTime": iso(T0 + timedelta(hours=2)),
                "digestS3Bucket": BUCKET,
                "digestS3Object": self.head_key,
                "digestPublicKeyFingerprint": FINGERPRINT,
                "digestSignatureAlgorithm": "SHA256withRSA",
                "previousDigestSignature": "",
                "logFiles": [],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        duplicate = original.replace(
            '"awsAccountId":"123456789012"',
            '"awsAccountId":"123456789012","awsAccountId":"999999999999"',
        )
        self.s3.objects[self.head_key] = gzip.compress(duplicate.encode("utf-8"))
        with self.assertRaisesRegex(CloudTrailDigestValidationError, "strict UTF-8 JSON"):
            self.validate()

    def test_interval_must_be_bounded_and_ordered(self):
        with self.assertRaises(ValueError):
            self.validator.validate_delivery_interval(start_time=T0, end_time=T0)
        with self.assertRaises(ValueError):
            self.validator.validate_delivery_interval(
                start_time=T0,
                end_time=T0 + timedelta(days=32),
            )


if __name__ == "__main__":
    unittest.main()
