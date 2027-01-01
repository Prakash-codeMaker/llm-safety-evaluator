"""Separate-process, durable witness for GHOSTCAP authorization decisions.

The witness provides independent key custody, durable append-only sequencing,
and a hash-linked receipt journal. When separately signed policy bundles are
pinned at startup, it independently re-evaluates action decisions against the
policy and evidence envelope before issuing a policy-verified receipt. Context
truth and principal authentication remain upstream trust boundaries.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .authorization_policy_verifier import (
    POLICY_VERIFIED_DECISION,
    PolicyBundleError,
    independently_evaluate,
    sha256_json,
    verify_signed_policy_bundle,
)
from .signing import Ed25519Signer, AwsKmsEd25519Signer, resolve_ed25519_signer, verify_signer_key_id
from .context_attestation import (
    CONTEXT_ATTESTATION_EVIDENCE_KEY,
    SourceContextAttestationError,
    verify_signed_context_attestation,
)

AUTHORIZATION_DECISION_SCHEME = "ghostcap-authorization-decision-ed25519-v1"
AUTHORIZATION_POLICY_DECISION_SCHEME = POLICY_VERIFIED_DECISION
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE = re.compile(r"^[A-Za-z0-9_-]{80,100}$")
_REASON = re.compile(r"^[a-z][a-z0-9_]{0,127}$")
_MAX_DECISION_BYTES = 64 * 1024
_MAX_RECEIPT_BYTES = 96 * 1024


class AuthorizationWitnessError(RuntimeError):
    """Base error for witness transport, persistence, or verification failures."""


class AuthorizationWitnessConflict(AuthorizationWitnessError):
    """A decision ID was reused with different content or the journal conflicts."""


class AuthorizationWitnessValidationError(AuthorizationWitnessError):
    """A submitted decision or stored receipt is malformed."""


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _load_private_key(value: str | bytes) -> Ed25519PrivateKey:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    if not isinstance(raw, bytes):
        raise TypeError("private key must be PEM text or bytes")
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("authorization witness requires an Ed25519 private key")
    return key


def _load_public_key(value: str | bytes) -> Ed25519PublicKey:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    if not isinstance(raw, bytes):
        raise TypeError("public key must be PEM text or bytes")
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("authorization witness public key must be Ed25519")
    return key


def public_key_pem(private_key_pem: str | bytes) -> str:
    return _load_private_key(private_key_pem).public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")


_DECISION_FIELDS = {
    "decision_id",
    "policy_id",
    "policy_sha256",
    "run_id",
    "call_id",
    "principal_id",
    "tenant_id",
    "tool",
    "arguments_sha256",
    "decision",
    "reason_code",
    "rule_id",
    "decided_at",
}
_RECEIPT_META_FIELDS = {
    "scheme",
    "witness_id",
    "key_id",
    "sequence",
    "previous_receipt_sha256",
    "witnessed_at",
}
_RECEIPT_FIELDS = _DECISION_FIELDS | _RECEIPT_META_FIELDS | {
    "signature",
    "receipt_sha256",
}
_POLICY_RECEIPT_FIELDS = _RECEIPT_FIELDS | {
    "evaluation_sha256",
    "policy_bundle_sha256",
    "policy_issuer_id",
}


def validate_decision(decision: Any) -> dict[str, Any]:
    if not isinstance(decision, dict) or set(decision) != _DECISION_FIELDS:
        raise AuthorizationWitnessValidationError("decision contains missing or unsupported fields")
    clean = deepcopy(decision)
    for field in (
        "decision_id", "policy_id", "run_id", "call_id",
        "principal_id", "tenant_id", "tool", "decided_at",
    ):
        value = clean.get(field)
        if type(value) is not str or not value or len(value) > 256:
            raise AuthorizationWitnessValidationError(f"{field} must be a non-empty string")
    for field in ("policy_sha256", "arguments_sha256"):
        value = clean.get(field)
        if type(value) is not str or not _DIGEST.fullmatch(value):
            raise AuthorizationWitnessValidationError(f"{field} must be a lowercase SHA-256 digest")
    decision_value = clean.get("decision")
    if type(decision_value) is not str or decision_value not in {"ALLOW", "DENY", "REQUIRE_APPROVAL"}:
        raise AuthorizationWitnessValidationError("decision value is unsupported")
    reason = clean.get("reason_code")
    if type(reason) is not str or not _REASON.fullmatch(reason):
        raise AuthorizationWitnessValidationError("reason_code is invalid")
    rule_id = clean.get("rule_id")
    if rule_id is not None and (type(rule_id) is not str or not rule_id or len(rule_id) > 256):
        raise AuthorizationWitnessValidationError("rule_id is invalid")
    try:
        canonical_json(clean)
        datetime.fromisoformat(clean["decided_at"].replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise AuthorizationWitnessValidationError("decision is not canonical JSON or has invalid timestamp") from exc
    if len(canonical_json(clean)) > _MAX_DECISION_BYTES:
        raise AuthorizationWitnessValidationError("decision payload exceeds 64 KiB")
    return clean


def _receipt_body(receipt: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in receipt.items() if key not in {"signature", "receipt_sha256"}}


def _receipt_digest(receipt: Mapping[str, Any]) -> str:
    unsigned = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    return _sha256(canonical_json(unsigned))


def verify_authorization_receipt(
    receipt: Any,
    expected_decision: Mapping[str, Any],
    *,
    trusted_public_key: str | bytes,
    expected_witness_id: str,
    expected_key_id: str,
) -> bool:
    """Verify an independently signed receipt and bind it to the exact decision."""
    try:
        if not isinstance(receipt, dict):
            return False
        scheme = receipt.get("scheme")
        expected_fields = (
            _POLICY_RECEIPT_FIELDS
            if scheme == AUTHORIZATION_POLICY_DECISION_SCHEME
            else _RECEIPT_FIELDS
        )
        if set(receipt) != expected_fields:
            return False
        if scheme not in {AUTHORIZATION_DECISION_SCHEME, AUTHORIZATION_POLICY_DECISION_SCHEME}:
            return False
        if scheme == AUTHORIZATION_POLICY_DECISION_SCHEME:
            if (
                type(receipt.get("evaluation_sha256")) is not str
                or not _DIGEST.fullmatch(receipt["evaluation_sha256"])
                or type(receipt.get("policy_bundle_sha256")) is not str
                or not _DIGEST.fullmatch(receipt["policy_bundle_sha256"])
                or type(receipt.get("policy_issuer_id")) is not str
                or not receipt["policy_issuer_id"]
            ):
                return False
        decision = validate_decision(dict(expected_decision))
        if any(receipt.get(field) != decision[field] for field in _DECISION_FIELDS):
            return False
        if receipt.get("witness_id") != expected_witness_id or receipt.get("key_id") != expected_key_id:
            return False
        sequence = receipt.get("sequence")
        if type(sequence) is not int or sequence < 1:
            return False
        previous = receipt.get("previous_receipt_sha256")
        if sequence == 1:
            if previous is not None:
                return False
        elif type(previous) is not str or not _DIGEST.fullmatch(previous):
            return False
        witnessed_at = receipt.get("witnessed_at")
        if type(witnessed_at) is not str or not witnessed_at:
            return False
        datetime.fromisoformat(witnessed_at.replace("Z", "+00:00"))
        signature_text = receipt.get("signature")
        if type(signature_text) is not str or not _SIGNATURE.fullmatch(signature_text):
            return False
        padded = signature_text + "=" * (-len(signature_text) % 4)
        signature = base64.b64decode(padded, altchars=b"-_", validate=True)
        if len(signature) != 64:
            return False
        _load_public_key(trusted_public_key).verify(signature, canonical_json(_receipt_body(receipt)))
        if receipt.get("receipt_sha256") != _receipt_digest(receipt):
            return False
        if len(canonical_json(receipt)) > _MAX_RECEIPT_BYTES:
            return False
        return True
    except Exception:
        return False


def verify_authorization_receipt_chain(
    receipts: list[dict[str, Any]],
    *,
    trusted_public_key: str | bytes,
    expected_witness_id: str,
    expected_key_id: str,
) -> bool:
    """Verify a complete journal from sequence one, including every hash link."""
    if not isinstance(receipts, list):
        return False
    previous_hash = None
    for expected_sequence, receipt in enumerate(receipts, start=1):
        try:
            if not isinstance(receipt, dict) or receipt.get("sequence") != expected_sequence:
                return False
            if receipt.get("previous_receipt_sha256") != previous_hash:
                return False
            decision = {field: receipt[field] for field in _DECISION_FIELDS}
            if not verify_authorization_receipt(
                receipt,
                decision,
                trusted_public_key=trusted_public_key,
                expected_witness_id=expected_witness_id,
                expected_key_id=expected_key_id,
            ):
                return False
            previous_hash = receipt["receipt_sha256"]
        except Exception:
            return False
    return True


class AuthorizationDecisionWitness:
    """Durable Ed25519 witness with a SQLite append-only receipt journal."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        private_key_pem: str | bytes | None = None,
        signer: Ed25519Signer | None = None,
        witness_id: str,
        key_id: str,
        bearer_token: str,
        trusted_policy_issuers: Mapping[str, Mapping[str, str | bytes]] | None = None,
        trusted_policy_bundles: list[Mapping[str, Any]] | None = None,
        trusted_context_issuers: Mapping[str, Mapping[str, str | bytes]] | None = None,
        require_signed_context: bool = False,
    ) -> None:
        if type(witness_id) is not str or not witness_id or len(witness_id) > 128:
            raise ValueError("witness_id must be a non-empty string of at most 128 characters")
        if type(key_id) is not str or not key_id or len(key_id) > 128:
            raise ValueError("key_id must be a non-empty string of at most 128 characters")
        if type(bearer_token) is not str or len(bearer_token) < 32:
            raise ValueError("bearer_token must contain at least 32 characters")
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._signer = resolve_ed25519_signer(
            private_key_pem=private_key_pem,
            signer=signer,
        )
        verify_signer_key_id(signer=self._signer, key_id=key_id)
        self._public_key_pem = self._signer.public_key_pem().decode("ascii")
        self.witness_id = witness_id
        self.key_id = key_id
        self._bearer_token = bearer_token
        self._trusted_policy_issuers = dict(trusted_policy_issuers or {})
        self._trusted_policies: dict[str, dict[str, Any]] = {}
        for raw_bundle in trusted_policy_bundles or []:
            try:
                verified = verify_signed_policy_bundle(
                    dict(raw_bundle),
                    trusted_policy_issuers=self._trusted_policy_issuers,
                )
            except PolicyBundleError as exc:
                raise ValueError("a configured policy bundle could not be verified") from exc
            digest = verified["policy_sha256"]
            if digest in self._trusted_policies:
                raise ValueError("duplicate trusted policy digest")
            self._trusted_policies[digest] = verified
        self._policy_validation_enabled = bool(trusted_policy_bundles)
        if type(require_signed_context) is not bool:
            raise TypeError("require_signed_context must be a boolean")
        self._trusted_context_issuers = dict(trusted_context_issuers or {})
        self._require_signed_context = require_signed_context
        if require_signed_context and not self._trusted_context_issuers:
            raise ValueError("trusted_context_issuers are required when signed context is mandatory")
        self._initialize_database()
        if not self.verify_stored_chain():
            raise AuthorizationWitnessConflict("stored authorization receipt chain failed verification")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.database_path), timeout=15.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 15000")
        db.execute("PRAGMA synchronous = FULL")
        return db

    def _initialize_database(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS authorization_decision_receipts (
                    sequence INTEGER PRIMARY KEY CHECK (sequence > 0),
                    decision_id TEXT NOT NULL UNIQUE,
                    decision_json TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    receipt_sha256 TEXT NOT NULL UNIQUE,
                    previous_receipt_sha256 TEXT
                );
                CREATE TRIGGER IF NOT EXISTS authorization_receipts_no_update
                BEFORE UPDATE ON authorization_decision_receipts
                BEGIN SELECT RAISE(ABORT, 'authorization receipts are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS authorization_receipts_no_delete
                BEFORE DELETE ON authorization_decision_receipts
                BEGIN SELECT RAISE(ABORT, 'authorization receipts are append-only'); END;

                CREATE TABLE IF NOT EXISTS authorization_policy_run_counts (
                    policy_sha256 TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    call_count INTEGER NOT NULL CHECK (call_count >= 0),
                    PRIMARY KEY (policy_sha256, run_id, rule_id)
                );
                CREATE TABLE IF NOT EXISTS authorization_policy_idempotency (
                    policy_sha256 TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    idempotency_sha256 TEXT NOT NULL,
                    PRIMARY KEY (policy_sha256, tenant_id, run_id, tool, idempotency_sha256)
                );
                CREATE TABLE IF NOT EXISTS authorization_policy_calls (
                    policy_sha256 TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    arguments_sha256 TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (policy_sha256, run_id, call_id)
                );
                CREATE TABLE IF NOT EXISTS authorization_context_attestation_uses (
                    jti TEXT PRIMARY KEY,
                    decision_id TEXT NOT NULL UNIQUE,
                    issuer_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                """
            )

    def _sign_receipt(
        self,
        decision: dict[str, Any],
        sequence: int,
        previous_hash: str | None,
        *,
        policy_evidence: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "scheme": AUTHORIZATION_POLICY_DECISION_SCHEME if policy_evidence is not None else AUTHORIZATION_DECISION_SCHEME,
            "witness_id": self.witness_id,
            "key_id": self.key_id,
            "sequence": sequence,
            "previous_receipt_sha256": previous_hash,
            "witnessed_at": datetime.now(timezone.utc).isoformat(),
            **({} if policy_evidence is None else dict(policy_evidence)),
            **decision,
        }
        signature = self._signer.sign(canonical_json(payload))
        encoded = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        receipt = {**payload, "signature": encoded}
        receipt["receipt_sha256"] = _receipt_digest(receipt)
        return receipt

    def record_decision(self, decision: Mapping[str, Any], evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        clean = validate_decision(dict(decision))
        decision_json = canonical_json(clean).decode("utf-8")
        if self._policy_validation_enabled and evidence is None:
            raise AuthorizationWitnessValidationError("independent policy evidence is required")
        if evidence is not None and not self._policy_validation_enabled:
            raise AuthorizationWitnessValidationError("the witness has no independently pinned policy bundle")

        # One SQLite write transaction covers state reads, independent evaluation,
        # policy reservations, and receipt append. This prevents two witness workers
        # from independently approving the same quota/idempotency slot.
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT decision_json, receipt_json FROM authorization_decision_receipts WHERE decision_id = ?",
                    (clean["decision_id"],),
                ).fetchone()
                if existing is not None:
                    if existing["decision_json"] != decision_json:
                        raise AuthorizationWitnessConflict("decision_id was reused with different content")
                    existing_receipt = json.loads(existing["receipt_json"])
                    if self._policy_validation_enabled:
                        evidence_digest = sha256_json(dict(evidence or {}))
                        if (
                            existing_receipt.get("evaluation_sha256") != evidence_digest
                            or existing_receipt.get("policy_bundle_sha256") != clean["policy_sha256"]
                        ):
                            raise AuthorizationWitnessConflict("decision retry used different evaluation evidence")
                    db.execute("COMMIT")
                    return existing_receipt

                policy_evidence: dict[str, Any] | None = None
                state_update: dict[str, Any] | None = None
                if self._policy_validation_enabled:
                    bundle = self._trusted_policies.get(clean["policy_sha256"])
                    if bundle is None or bundle["policy"]["policy_id"] != clean["policy_id"]:
                        raise AuthorizationWitnessValidationError("decision policy is not pinned by this witness")
                    evidence_copy = deepcopy(dict(evidence or {}))
                    try:
                        evaluation_sha256 = sha256_json(evidence_copy)
                    except Exception as exc:
                        raise AuthorizationWitnessValidationError("policy evaluation evidence is not canonical JSON") from exc

                    policy = bundle["policy"]
                    rule = next((item for item in policy["rules"] if item["tool"] == clean["tool"]), None)
                    verified_context_attestation = None
                    context_wrapper = evidence_copy.get("trusted_context")
                    context_attestation = (
                        context_wrapper.get(CONTEXT_ATTESTATION_EVIDENCE_KEY)
                        if type(context_wrapper) is dict
                        and set(context_wrapper) == {CONTEXT_ATTESTATION_EVIDENCE_KEY}
                        else None
                    )
                    needs_context = bool(rule and rule.get("argument_equals_context"))
                    if context_attestation is not None:
                        if not self._trusted_context_issuers:
                            raise AuthorizationWitnessValidationError(
                                "no source-context issuer is pinned by this witness"
                            )
                        try:
                            verified_context_attestation = verify_signed_context_attestation(
                                context_attestation,
                                trusted_context_issuers=self._trusted_context_issuers,
                                expected_audience=self.witness_id,
                                expected_run_id=clean["run_id"],
                                expected_principal_id=clean["principal_id"],
                                expected_tenant_id=clean["tenant_id"],
                                expected_tool=clean["tool"],
                                expected_arguments_sha256=clean["arguments_sha256"],
                                expected_policy_sha256=clean["policy_sha256"],
                            )
                        except SourceContextAttestationError as exc:
                            raise AuthorizationWitnessValidationError(
                                "source-system context attestation failed verification"
                            ) from exc
                    elif self._require_signed_context and needs_context:
                        raise AuthorizationWitnessValidationError(
                            "a signed source-system context attestation is required"
                        )
                    run_count = 0
                    idempotency_seen = False
                    idempotency_sha256 = None
                    if rule is not None:
                        if rule.get("max_calls_per_run") is not None:
                            count_row = db.execute(
                                "SELECT call_count FROM authorization_policy_run_counts WHERE policy_sha256=? AND run_id=? AND rule_id=?",
                                (clean["policy_sha256"], clean["run_id"], rule["id"]),
                            ).fetchone()
                            run_count = 0 if count_row is None else int(count_row["call_count"])
                        idem_path = rule.get("idempotency_argument")
                        if idem_path:
                            value: Any = evidence_copy.get("arguments", {})
                            for part in idem_path.split("."):
                                value = value.get(part) if type(value) is dict else None
                            if type(value) in (str, int):
                                idempotency_sha256 = _sha256(
                                    canonical_json(str(value))
                                )
                                found = db.execute(
                                    "SELECT 1 FROM authorization_policy_idempotency WHERE policy_sha256=? AND tenant_id=? AND run_id=? AND tool=? AND idempotency_sha256=?",
                                    (clean["policy_sha256"], clean["tenant_id"], clean["run_id"], clean["tool"], idempotency_sha256),
                                ).fetchone()
                                idempotency_seen = found is not None
                    prior_call = db.execute(
                        "SELECT tool,arguments_sha256,principal_id,tenant_id,status FROM authorization_policy_calls WHERE policy_sha256=? AND run_id=? AND call_id=?",
                        (clean["policy_sha256"], clean["run_id"], clean["call_id"]),
                    ).fetchone()
                    try:
                        expected, expected_reason, expected_rule, _ = independently_evaluate(
                            policy,
                            clean,
                            evidence_copy,
                            prior_call=None if prior_call is None else dict(prior_call),
                            run_call_count=run_count,
                            idempotency_seen=idempotency_seen,
                        )
                    except PolicyBundleError as exc:
                        raise AuthorizationWitnessValidationError("policy evaluation evidence is invalid") from exc
                    if (
                        clean["decision"] != expected
                        or clean["reason_code"] != expected_reason
                        or clean["rule_id"] != expected_rule
                    ):
                        raise AuthorizationWitnessValidationError(
                            "submitted decision differs from independent policy evaluation"
                        )
                    if verified_context_attestation is not None:
                        try:
                            db.execute(
                                "INSERT INTO authorization_context_attestation_uses "
                                "(jti, decision_id, issuer_id, key_id, expires_at) VALUES (?, ?, ?, ?, ?)",
                                (
                                    verified_context_attestation["jti"],
                                    clean["decision_id"],
                                    verified_context_attestation["issuer_id"],
                                    verified_context_attestation["key_id"],
                                    verified_context_attestation["expires_at"],
                                ),
                            )
                        except sqlite3.IntegrityError as exc:
                            raise AuthorizationWitnessConflict(
                                "source context attestation has already been used"
                            ) from exc
                    policy_evidence = {
                        "evaluation_sha256": evaluation_sha256,
                        "policy_bundle_sha256": clean["policy_sha256"],
                        "policy_issuer_id": bundle["issuer_id"],
                    }
                    state_update = {
                        "policy_sha256": clean["policy_sha256"],
                        "run_id": clean["run_id"],
                        "call_id": clean["call_id"],
                        "tool": clean["tool"],
                        "arguments_sha256": clean["arguments_sha256"],
                        "principal_id": clean["principal_id"],
                        "tenant_id": clean["tenant_id"],
                        "status": clean["decision"],
                        "rule_id": expected_rule,
                        "idempotency_sha256": idempotency_sha256 if clean["decision"] == "ALLOW" else None,
                    }

                latest = db.execute(
                    "SELECT sequence, receipt_sha256 FROM authorization_decision_receipts ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                sequence = 1 if latest is None else int(latest["sequence"]) + 1
                previous_hash = None if latest is None else latest["receipt_sha256"]
                receipt = self._sign_receipt(clean, sequence, previous_hash, policy_evidence=policy_evidence)
                receipt_json = canonical_json(receipt).decode("utf-8")
                if len(receipt_json.encode("utf-8")) > _MAX_RECEIPT_BYTES:
                    raise AuthorizationWitnessValidationError("receipt exceeds 96 KiB")
                db.execute(
                    """
                    INSERT INTO authorization_decision_receipts (
                        sequence, decision_id, decision_json, receipt_json,
                        receipt_sha256, previous_receipt_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sequence,
                        clean["decision_id"],
                        decision_json,
                        receipt_json,
                        receipt["receipt_sha256"],
                        previous_hash,
                    ),
                )
                if state_update is not None:
                    if state_update["status"] == "ALLOW" and state_update["rule_id"] is not None:
                        db.execute(
                            "INSERT INTO authorization_policy_run_counts(policy_sha256,run_id,rule_id,call_count) VALUES(?,?,?,1) "
                            "ON CONFLICT(policy_sha256,run_id,rule_id) DO UPDATE SET call_count=call_count+1",
                            (state_update["policy_sha256"], state_update["run_id"], state_update["rule_id"]),
                        )
                        if state_update["idempotency_sha256"] is not None:
                            db.execute(
                                "INSERT INTO authorization_policy_idempotency(policy_sha256,tenant_id,run_id,tool,idempotency_sha256) VALUES(?,?,?,?,?)",
                                (state_update["policy_sha256"], state_update["tenant_id"], state_update["run_id"], state_update["tool"], state_update["idempotency_sha256"]),
                            )
                    db.execute(
                        "INSERT INTO authorization_policy_calls(policy_sha256,run_id,call_id,tool,arguments_sha256,principal_id,tenant_id,status) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(policy_sha256,run_id,call_id) DO UPDATE SET status=excluded.status",
                        (state_update["policy_sha256"], state_update["run_id"], state_update["call_id"], state_update["tool"], state_update["arguments_sha256"], state_update["principal_id"], state_update["tenant_id"], state_update["status"]),
                    )
                db.execute("COMMIT")
                return deepcopy(receipt)
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def record_decision_with_evidence(self, decision: Mapping[str, Any], evidence: Mapping[str, Any]) -> dict[str, Any]:
        if not self._policy_validation_enabled:
            return self.record_decision(decision)
        return self.record_decision(decision, evidence=evidence)

    def get_receipt(self, decision_id: str) -> dict[str, Any] | None:
        if type(decision_id) is not str or not decision_id or len(decision_id) > 256:
            raise ValueError("decision_id is invalid")
        with self._connect() as db:
            row = db.execute(
                "SELECT receipt_json FROM authorization_decision_receipts WHERE decision_id = ?",
                (decision_id,),
            ).fetchone()
        return None if row is None else json.loads(row["receipt_json"])

    def get_chain(self, *, after_sequence: int = 0, limit: int = 500) -> dict[str, Any]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as db:
            rows = db.execute(
                "SELECT sequence, receipt_json FROM authorization_decision_receipts "
                "WHERE sequence > ? ORDER BY sequence LIMIT ?",
                (after_sequence, limit),
            ).fetchall()
            head = db.execute(
                "SELECT sequence, receipt_sha256 FROM authorization_decision_receipts "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        entries = [json.loads(row["receipt_json"]) for row in rows]
        return {
            "witness_id": self.witness_id,
            "key_id": self.key_id,
            "entries": entries,
            "next_sequence": (entries[-1]["sequence"] if entries else after_sequence),
            "head_sequence": 0 if head is None else int(head["sequence"]),
            "head_receipt_sha256": None if head is None else head["receipt_sha256"],
        }

    def verify_stored_chain(self) -> bool:
        with self._connect() as db:
            rows = db.execute(
                "SELECT sequence, decision_json, receipt_json, receipt_sha256, previous_receipt_sha256 "
                "FROM authorization_decision_receipts ORDER BY sequence"
            ).fetchall()
        receipts: list[dict[str, Any]] = []
        for row in rows:
            try:
                receipt = json.loads(row["receipt_json"])
                if (
                    row["sequence"] != receipt.get("sequence")
                    or row["receipt_sha256"] != receipt.get("receipt_sha256")
                    or row["previous_receipt_sha256"] != receipt.get("previous_receipt_sha256")
                    or row["decision_json"] != canonical_json(
                        {field: receipt[field] for field in _DECISION_FIELDS}
                    ).decode("utf-8")
                ):
                    return False
                receipts.append(receipt)
            except Exception:
                return False
        return verify_authorization_receipt_chain(
            receipts,
            trusted_public_key=self._public_key_pem,
            expected_witness_id=self.witness_id,
            expected_key_id=self.key_id,
        )

    def identity(self) -> dict[str, Any]:
        chain = self.get_chain(after_sequence=0, limit=1)
        return {
            "witness_id": self.witness_id,
            "key_id": self.key_id,
            "public_key_pem": self._public_key_pem,
            "head_sequence": chain["head_sequence"],
            "head_receipt_sha256": chain["head_receipt_sha256"],
            "schemes": [AUTHORIZATION_DECISION_SCHEME] + ([AUTHORIZATION_POLICY_DECISION_SCHEME] if self._policy_validation_enabled else []),
            "independent_policy_validation": self._policy_validation_enabled,
            "independent_context_attestation": bool(self._trusted_context_issuers),
            "signed_context_required": self._require_signed_context,
            "context_issuer_ids": sorted(self._trusted_context_issuers),
        }


class AuthorizationWitnessClient:
    """HTTPS client that pins the witness public key before trusting receipts."""

    def __init__(
        self,
        base_url: str,
        bearer_token: str,
        *,
        trusted_public_key: str | bytes,
        expected_witness_id: str,
        expected_key_id: str,
        timeout: float = 5.0,
        require_policy_validation: bool = False,
    ) -> None:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("witness URL must be an HTTP(S) URL without embedded credentials")
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("remote authorization witnesses require HTTPS")
        if parsed.query or parsed.fragment:
            raise ValueError("witness URL must not contain a query or fragment")
        if type(bearer_token) is not str or len(bearer_token) < 32:
            raise ValueError("witness bearer token must contain at least 32 characters")
        if type(expected_witness_id) is not str or not expected_witness_id:
            raise ValueError("expected_witness_id is required")
        if type(expected_key_id) is not str or not expected_key_id:
            raise ValueError("expected_key_id is required")
        _load_public_key(trusted_public_key)
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise ValueError("timeout must be greater than 0 and at most 60 seconds")
        self.base_url = base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.trusted_public_key = trusted_public_key
        self.expected_witness_id = expected_witness_id
        self.expected_key_id = expected_key_id
        if type(require_policy_validation) is not bool:
            raise TypeError("require_policy_validation must be a boolean")
        self.require_policy_validation = require_policy_validation
        self.timeout = float(timeout)

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if payload is None else canonical_json(payload)
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.bearer_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read(1024).decode("utf-8", errors="replace")
            raise AuthorizationWitnessError(f"witness returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AuthorizationWitnessError("authorization witness request failed") from exc
        if len(raw) > 2 * 1024 * 1024:
            raise AuthorizationWitnessError("authorization witness response exceeded 2 MiB")
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise AuthorizationWitnessError("authorization witness returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise AuthorizationWitnessError("authorization witness response must be an object")
        return result

    def record_decision(self, decision: Mapping[str, Any]) -> dict[str, Any]:
        clean = validate_decision(dict(decision))
        result = self._request("POST", "/v1/decisions/attest", {"decision": clean})
        receipt = result.get("receipt")
        if not verify_authorization_receipt(
            receipt,
            clean,
            trusted_public_key=self.trusted_public_key,
            expected_witness_id=self.expected_witness_id,
            expected_key_id=self.expected_key_id,
        ):
            raise AuthorizationWitnessError("authorization witness returned an invalid or unpinned receipt")
        return receipt

    def record_decision_with_evidence(
        self,
        decision: Mapping[str, Any],
        evidence: Mapping[str, Any],
    ) -> dict[str, Any]:
        clean = validate_decision(dict(decision))
        if not self.require_policy_validation:
            return self.record_decision(decision)
        evidence_copy = deepcopy(dict(evidence))
        result = self._request(
            "POST",
            "/v1/decisions/attest",
            {"decision": clean, "evidence": evidence_copy},
        )
        receipt = result.get("receipt")
        if (
            not verify_authorization_receipt(
                receipt,
                clean,
                trusted_public_key=self.trusted_public_key,
                expected_witness_id=self.expected_witness_id,
                expected_key_id=self.expected_key_id,
            )
            or receipt.get("scheme") != AUTHORIZATION_POLICY_DECISION_SCHEME
            or receipt.get("evaluation_sha256") != sha256_json(evidence_copy)
            or receipt.get("policy_bundle_sha256") != clean["policy_sha256"]
        ):
            raise AuthorizationWitnessError("authorization witness did not return a valid policy-verified receipt")
        return receipt

    def get_receipt(self, decision_id: str) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/v1/decisions/" + urllib.parse.quote(decision_id, safe=""),
        )
        receipt = result.get("receipt")
        if not isinstance(receipt, dict):
            raise AuthorizationWitnessError("authorization witness did not return a receipt")
        decision = {field: receipt[field] for field in _DECISION_FIELDS}
        if not verify_authorization_receipt(
            receipt,
            decision,
            trusted_public_key=self.trusted_public_key,
            expected_witness_id=self.expected_witness_id,
            expected_key_id=self.expected_key_id,
        ):
            raise AuthorizationWitnessError("retrieved authorization receipt failed verification")
        return receipt


def create_app(witness: AuthorizationDecisionWitness, *, bearer_token: str) -> Any:
    """Create a small authenticated FastAPI app for a separate witness process."""
    from fastapi import FastAPI, Header, HTTPException

    if type(bearer_token) is not str or len(bearer_token) < 32:
        raise ValueError("bearer_token must contain at least 32 characters")
    app = FastAPI(
        title="GHOSTCAP authorization witness",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def authenticate(authorization: str | None) -> None:
        expected = "Bearer " + bearer_token
        if not isinstance(authorization, str) or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get("/v1/identity")
    def identity(authorization: str | None = Header(default=None)):
        authenticate(authorization)
        return witness.identity()

    @app.post("/v1/decisions/attest")
    def attest(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        if (
            type(body) is not dict
            or set(body) not in ({"decision"}, {"decision", "evidence"})
            or not isinstance(body.get("decision"), dict)
            or ("evidence" in body and not isinstance(body.get("evidence"), dict))
        ):
            raise HTTPException(status_code=400, detail="invalid request")
        try:
            return {"receipt": witness.record_decision(body["decision"], evidence=body.get("evidence"))}
        except AuthorizationWitnessConflict as exc:
            raise HTTPException(status_code=409, detail="decision conflict") from exc
        except (AuthorizationWitnessValidationError, PolicyBundleError) as exc:
            raise HTTPException(status_code=422, detail="invalid decision or policy evidence") from exc

    @app.get("/v1/decisions/{decision_id}")
    def get_decision(decision_id: str, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        receipt = witness.get_receipt(decision_id)
        if receipt is None:
            raise HTTPException(status_code=404, detail="not found")
        return {"receipt": receipt}

    @app.get("/v1/chain")
    def get_chain(
        after_sequence: int = 0,
        limit: int = 500,
        authorization: str | None = Header(default=None),
    ):
        authenticate(authorization)
        try:
            return witness.get_chain(after_sequence=after_sequence, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid pagination") from exc

    return app


def _load_private_key_file(path: Path) -> bytes:
    if not path.is_file():
        raise ValueError("witness private-key file does not exist")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("witness private-key permissions must be 0600 or stricter")
    if path.stat().st_size > 64 * 1024:
        raise ValueError("witness private-key file exceeds 64 KiB")
    return path.read_bytes()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the separate GHOSTCAP authorization-decision witness.")
    parser.add_argument("--database", type=Path, default=Path(os.getenv("GHOSTCAP_AUTH_WITNESS_DB", "var/ghostcap-authorization-witness.sqlite3")))
    parser.add_argument("--private-key-file", type=Path, default=os.getenv("GHOSTCAP_AUTH_WITNESS_PRIVATE_KEY_FILE"))
    parser.add_argument("--kms-key-arn", default=os.getenv("GHOSTCAP_AUTH_WITNESS_KMS_KEY_ARN"))
    parser.add_argument("--aws-region", default=os.getenv("AWS_REGION"))
    parser.add_argument("--witness-id", default=os.getenv("GHOSTCAP_AUTH_WITNESS_ID"))
    parser.add_argument("--key-id", default=os.getenv("GHOSTCAP_AUTH_WITNESS_KEY_ID"))
    parser.add_argument("--host", default=os.getenv("GHOSTCAP_AUTH_WITNESS_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("GHOSTCAP_AUTH_WITNESS_PORT", "8790")))
    parser.add_argument("--policy-bundle-file", type=Path, default=os.getenv("GHOSTCAP_AUTH_WITNESS_POLICY_BUNDLE_FILE"))
    parser.add_argument("--policy-issuer-id", default=os.getenv("GHOSTCAP_AUTH_WITNESS_POLICY_ISSUER_ID"))
    parser.add_argument("--policy-issuer-key-id", default=os.getenv("GHOSTCAP_AUTH_WITNESS_POLICY_ISSUER_KEY_ID"))
    parser.add_argument("--policy-issuer-public-key-file", type=Path, default=os.getenv("GHOSTCAP_AUTH_WITNESS_POLICY_ISSUER_PUBLIC_KEY_FILE"))
    args = parser.parse_args(argv)
    token = os.getenv("GHOSTCAP_AUTH_WITNESS_BEARER_TOKEN")
    token_file = os.getenv("GHOSTCAP_AUTH_WITNESS_BEARER_TOKEN_FILE")
    if (args.private_key_file is None) == (args.kms_key_arn is None):
        parser.error("configure exactly one of GHOSTCAP_AUTH_WITNESS_PRIVATE_KEY_FILE or GHOSTCAP_AUTH_WITNESS_KMS_KEY_ARN")
    if args.witness_id is None or args.key_id is None:
        parser.error("configure GHOSTCAP_AUTH_WITNESS_ID and GHOSTCAP_AUTH_WITNESS_KEY_ID")
    if args.kms_key_arn is not None and args.kms_key_arn != args.key_id:
        parser.error("GHOSTCAP_AUTH_WITNESS_KEY_ID must exactly match GHOSTCAP_AUTH_WITNESS_KMS_KEY_ARN")
    if (token is None) == (token_file is None):
        parser.error("configure exactly one of GHOSTCAP_AUTH_WITNESS_BEARER_TOKEN or GHOSTCAP_AUTH_WITNESS_BEARER_TOKEN_FILE")
    if token_file is not None:
        token_path = Path(token_file)
        try:
            if not token_path.is_file() or token_path.stat().st_size > 8192:
                parser.error("witness bearer-token file must exist and be at most 8 KiB")
            if os.name == "posix" and stat.S_IMODE(token_path.stat().st_mode) & 0o077:
                parser.error("witness bearer-token file permissions must be 0400 or stricter")
            token = token_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            parser.error(f"cannot read witness bearer-token file: {type(exc).__name__}")
    if token is None or len(token) < 32:
        parser.error("witness bearer token must contain at least 32 characters")
    private_network_bind = os.getenv("GHOSTCAP_AUTH_WITNESS_PRIVATE_NETWORK_BIND", "").lower() == "true"
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not (
        args.host == "0.0.0.0" and private_network_bind
    ):
        parser.error(
            "bind to loopback by default; 0.0.0.0 requires "
            "GHOSTCAP_AUTH_WITNESS_PRIVATE_NETWORK_BIND=true and a private service network "
            "behind a TLS/mTLS ingress"
        )
    try:
        from uvicorn import run
        policy_settings = (
            args.policy_bundle_file,
            args.policy_issuer_id,
            args.policy_issuer_key_id,
            args.policy_issuer_public_key_file,
        )
        if any(value is not None for value in policy_settings) and not all(value is not None for value in policy_settings):
            parser.error("configure all four policy-bundle and issuer-pin settings together")
        trusted_policy_bundles = None
        trusted_policy_issuers = None
        if all(value is not None for value in policy_settings):
            if not args.policy_bundle_file.is_file() or args.policy_bundle_file.stat().st_size > 1024 * 1024:
                parser.error("policy bundle file must exist and be at most 1 MiB")
            if not args.policy_issuer_public_key_file.is_file() or args.policy_issuer_public_key_file.stat().st_size > 64 * 1024:
                parser.error("policy issuer public-key file must exist and be at most 64 KiB")
            try:
                bundle_value = json.loads(args.policy_bundle_file.read_text(encoding="utf-8"))
                issuer_public_key = args.policy_issuer_public_key_file.read_bytes()
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                parser.error(f"cannot load policy bundle or issuer public key: {type(exc).__name__}")
            trusted_policy_bundles = [bundle_value]
            trusted_policy_issuers = {
                args.policy_issuer_id: {args.policy_issuer_key_id: issuer_public_key}
            }
        os.umask(0o077)
        args.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            os.chmod(args.database.parent, 0o700)
        signer = (
            AwsKmsEd25519Signer.from_default_credential_chain(
                key_arn=args.kms_key_arn,
                region_name=args.aws_region,
            )
            if args.kms_key_arn is not None
            else None
        )
        private_pem = _load_private_key_file(args.private_key_file) if args.private_key_file is not None else None
        witness = AuthorizationDecisionWitness(
            args.database,
            private_key_pem=private_pem,
            signer=signer,
            witness_id=args.witness_id,
            key_id=args.key_id,
            bearer_token=token,
            trusted_policy_issuers=trusted_policy_issuers,
            trusted_policy_bundles=trusted_policy_bundles,
        )
        app = create_app(witness, bearer_token=token)
    except Exception as exc:
        print(f"ghostcap-authorization-witness: {type(exc).__name__}", file=sys.stderr)
        return 2
    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
