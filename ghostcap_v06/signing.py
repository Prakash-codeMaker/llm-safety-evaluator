"""Ed25519 signing interfaces for local keys and AWS KMS/HSM-backed custody.

The signing payload is the exact canonical JSON bytes already used by GHOSTCAP
receipt verifiers. AWS KMS uses ECC_NIST_EDWARDS25519 with
ED25519_SHA_512 + MessageType=RAW, which yields ordinary Ed25519 signatures
verified by the existing cryptography Ed25519PublicKey implementation.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


class SigningConfigurationError(ValueError):
    """A configured signing key is not suitable for GHOSTCAP Ed25519 receipts."""


class SigningOperationError(RuntimeError):
    """A signing provider failed to produce a receipt signature."""


@runtime_checkable
class Ed25519Signer(Protocol):
    """Minimal synchronous signer interface accepted by GHOSTCAP components."""

    key_id: str | None

    def sign(self, message: bytes) -> bytes:
        """Sign exact message bytes using Ed25519."""

    def public_key_pem(self) -> bytes:
        """Return the SubjectPublicKeyInfo public key used to verify signatures."""


class LocalEd25519Signer:
    """Local PEM-backed signer retained for development and test deployments."""

    key_id: str | None = None

    def __init__(self, private_key_pem: str | bytes) -> None:
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError as exc:
            raise RuntimeError(
                "install cryptography to use the GHOSTCAP Ed25519 signing interface"
            ) from exc
        raw = private_key_pem.encode("utf-8") if isinstance(private_key_pem, str) else private_key_pem
        if type(raw) is not bytes:
            raise TypeError("private_key_pem must be PEM text or bytes")
        try:
            private_key = serialization.load_pem_private_key(raw, password=None)
        except Exception as exc:
            raise SigningConfigurationError("Ed25519 private key PEM could not be loaded") from exc
        if not isinstance(private_key, Ed25519PrivateKey):
            raise SigningConfigurationError("GHOSTCAP receipt signers require an Ed25519 private key")
        self._private_key = private_key

    def sign(self, message: bytes) -> bytes:
        if type(message) is not bytes:
            raise TypeError("signing message must be bytes")
        return self._private_key.sign(message)

    def public_key_pem(self) -> bytes:
        from cryptography.hazmat.primitives import serialization

        return self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )


class AwsKmsEd25519Signer:
    """Ed25519 signer backed by an AWS KMS asymmetric key and workload IAM role.

    The KMS key must use KeySpec ECC_NIST_EDWARDS25519 and KeyUsage SIGN_VERIFY.
    Only a key ARN is accepted (no alias), to prevent alias retargeting from
    silently changing the receipt signer. The private key remains in KMS.
    """

    _MAX_RAW_MESSAGE_BYTES = 4096
    _SIGNING_ALGORITHM = "ED25519_SHA_512"

    def __init__(self, *, kms_client: object, key_arn: str) -> None:
        if type(key_arn) is not str or not key_arn.startswith("arn:") or ":key/" not in key_arn:
            raise SigningConfigurationError("AWS KMS signer requires an immutable KMS key ARN")
        if not callable(getattr(kms_client, "get_public_key", None)) or not callable(
            getattr(kms_client, "sign", None)
        ):
            raise TypeError("kms_client must provide get_public_key and sign methods")
        self.key_id = key_arn
        self._kms = kms_client
        try:
            metadata = kms_client.get_public_key(KeyId=key_arn)
        except Exception as exc:
            raise SigningConfigurationError("AWS KMS GetPublicKey failed for the configured key ARN") from exc
        if metadata.get("KeyId") != key_arn:
            raise SigningConfigurationError("AWS KMS returned a different key ARN than the configured pin")
        if metadata.get("KeySpec") != "ECC_NIST_EDWARDS25519":
            raise SigningConfigurationError("AWS KMS key spec must be ECC_NIST_EDWARDS25519")
        if metadata.get("KeyUsage") != "SIGN_VERIFY":
            raise SigningConfigurationError("AWS KMS key usage must be SIGN_VERIFY")
        if self._SIGNING_ALGORITHM not in metadata.get("SigningAlgorithms", []):
            raise SigningConfigurationError("AWS KMS key does not advertise ED25519_SHA_512")
        der = metadata.get("PublicKey")
        if type(der) is not bytes or not der or len(der) > 8192:
            raise SigningConfigurationError("AWS KMS returned an invalid Ed25519 public key")
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

            public_key = serialization.load_der_public_key(der)
            if not isinstance(public_key, Ed25519PublicKey):
                raise TypeError("not an Ed25519 public key")
            self._public_key_pem = public_key.public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            self._public_key = public_key
        except Exception as exc:
            raise SigningConfigurationError("AWS KMS public key is not a valid Ed25519 SPKI key") from exc

    @classmethod
    def from_default_credential_chain(
        cls,
        *,
        key_arn: str,
        region_name: str | None = None,
        kms_client: object | None = None,
    ) -> "AwsKmsEd25519Signer":
        """Create a KMS client through boto3's default workload credential chain.

        On AWS, prefer a task/instance/pod role. This method deliberately does
        not accept static access keys or secret keys.
        """
        if kms_client is None:
            try:
                import boto3
            except ImportError as exc:
                raise RuntimeError(
                    "install ghostcap-eval[aws-kms] to use AWS KMS signing"
                ) from exc
            kms_client = boto3.client("kms", region_name=region_name)
        return cls(kms_client=kms_client, key_arn=key_arn)

    def sign(self, message: bytes) -> bytes:
        if type(message) is not bytes:
            raise TypeError("signing message must be bytes")
        if not message:
            raise ValueError("signing message must not be empty")
        if len(message) > self._MAX_RAW_MESSAGE_BYTES:
            raise ValueError(
                "AWS KMS Ed25519 RAW signing is limited to 4096 message bytes; "
                "reduce the receipt payload before attempting an external pre-hash scheme"
            )
        try:
            response = self._kms.sign(
                KeyId=self.key_id,
                Message=message,
                MessageType="RAW",
                SigningAlgorithm=self._SIGNING_ALGORITHM,
            )
            if response.get("KeyId") != self.key_id or response.get("SigningAlgorithm") != self._SIGNING_ALGORITHM:
                raise SigningOperationError("AWS KMS response key or algorithm does not match the configured pin")
            signature = response.get("Signature")
            if type(signature) is not bytes or len(signature) != 64:
                raise SigningOperationError("AWS KMS returned an invalid Ed25519 signature")
            self._public_key.verify(signature, message)
            return signature
        except SigningOperationError:
            raise
        except Exception as exc:
            raise SigningOperationError("AWS KMS Ed25519 signing failed or returned an unverifiable signature") from exc

    def public_key_pem(self) -> bytes:
        return self._public_key_pem


def resolve_ed25519_signer(
    *,
    private_key_pem: str | bytes | None,
    signer: Ed25519Signer | None,
) -> Ed25519Signer:
    """Require exactly one local or remote signer and validate its interface."""
    if (private_key_pem is None) == (signer is None):
        raise SigningConfigurationError("provide exactly one of private_key_pem or signer")
    resolved: Ed25519Signer = (
        LocalEd25519Signer(private_key_pem)
        if signer is None
        else signer
    )
    if not isinstance(resolved, Ed25519Signer):
        raise TypeError("signer must implement Ed25519Signer")
    return resolved


def verify_signer_key_id(*, signer: Ed25519Signer, key_id: str) -> None:
    """Ensure receipt metadata cannot name a different key than the signer."""
    if signer.key_id is not None and signer.key_id != key_id:
        raise SigningConfigurationError(
            "receipt key_id must exactly match the configured remote signing key ID"
        )
