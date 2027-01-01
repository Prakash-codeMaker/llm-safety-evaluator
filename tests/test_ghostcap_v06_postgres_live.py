"""Live PostgreSQL integration tests for the source-context issuer.

Set GHOSTCAP_TEST_POSTGRES_DSN to a disposable PostgreSQL database to run.
The ordinary unit suite skips this module when no integration database exists.
"""
import hashlib
import os
import unittest
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.context_attestation import (
    canonical_json,
    verify_signed_context_attestation,
)
from ghostcap_v06.postgres_context_issuer import (
    AuthenticatedSourceIdentity,
    PostgresSourceContextIssuer,
    SourceContextAmbiguous,
    SourceContextIssuerError,
)


class LivePostgresContextIssuerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("GHOSTCAP_TEST_POSTGRES_DSN")
        if not cls.dsn:
            raise unittest.SkipTest("GHOSTCAP_TEST_POSTGRES_DSN is not configured")
        try:
            import psycopg
        except ImportError:
            raise unittest.SkipTest("psycopg is not installed") from None

        cls.psycopg = psycopg
        suffix = uuid.uuid4().hex
        cls.table = "ghostcap_context_" + suffix
        cls.sequence = "ghostcap_sequence_" + suffix
        cls.connection = psycopg.connect(cls.dsn, autocommit=True)
        cls.connection.execute(
            f"CREATE TABLE public.{cls.table} ("
            "order_id TEXT NOT NULL, customer_id TEXT NOT NULL, "
            "principal_id TEXT NOT NULL, tenant_id TEXT NOT NULL, "
            "run_id TEXT NOT NULL, tool TEXT NOT NULL)"
        )
        cls.connection.execute(
            f"INSERT INTO public.{cls.table} "
            "(order_id, customer_id, principal_id, tenant_id, run_id, tool) "
            "VALUES (%s, %s, %s, %s, %s, %s), (%s, %s, %s, %s, %s, %s)",
            (
                "ORD-1042", "C-77", "support-agent-a", "tenant-a", "run-live", "lookup_order",
                "ORD-1042", "C-88", "support-agent-b", "tenant-b", "run-live", "lookup_order",
            ),
        )

        private = Ed25519PrivateKey.generate()
        cls.private_pem = private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        cls.public_pem = private.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        cls.policy_sha256 = hashlib.sha256(b"ghostcap-live-postgres-policy").hexdigest()
        cls.issuer_id = "live-postgres-source"
        cls.key_id = "live-postgres-key-1"
        cls.audience = "live-integration-witness"

    @classmethod
    def tearDownClass(cls):
        connection = getattr(cls, "connection", None)
        if connection is not None:
            try:
                connection.execute(f"DROP TABLE IF EXISTS public.{cls.table}")
                connection.execute(f"DROP SEQUENCE IF EXISTS public.{cls.sequence}")
            finally:
                connection.close()

    @classmethod
    def _query(cls):
        return (
            "SELECT order_id, customer_id, "
            "current_setting('transaction_read_only') AS transaction_read_only, "
            "current_setting('statement_timeout')::interval = interval '2 seconds' AS statement_timeout_is_two_seconds "
            f"FROM public.{cls.table} "
            "WHERE order_id = %(arg_order_id)s "
            "AND principal_id = %(principal_id)s "
            "AND tenant_id = %(tenant_id)s "
            "AND run_id = %(run_id)s AND tool = %(tool)s"
        )

    @classmethod
    def _issuer(cls, query=None, statement_timeout_ms=2000):
        return PostgresSourceContextIssuer(
            dsn=cls.dsn,
            context_query=cls._query() if query is None else query,
            issuer_id=cls.issuer_id,
            key_id=cls.key_id,
            private_key_pem=cls.private_pem,
            audience=cls.audience,
            policy_sha256=cls.policy_sha256,
            statement_timeout_ms=statement_timeout_ms,
        )

    def test_real_lookup_is_tenant_scoped_read_only_and_signed(self):
        issuer = self._issuer()
        arguments = {"order_id": "ORD-1042"}
        identity_a = AuthenticatedSourceIdentity("support-agent-a", "tenant-a")
        identity_b = AuthenticatedSourceIdentity("support-agent-b", "tenant-b")

        attestation_a = issuer.issue(
            identity=identity_a, run_id="run-live", tool="lookup_order", arguments=arguments
        )
        attestation_b = issuer.issue(
            identity=identity_b, run_id="run-live", tool="lookup_order", arguments=arguments
        )

        self.assertEqual(
            attestation_a["body"]["context"]["verified"]["customer_id"], "C-77"
        )
        self.assertEqual(
            attestation_b["body"]["context"]["verified"]["customer_id"], "C-88"
        )
        verified = attestation_a["body"]["context"]["verified"]
        self.assertEqual(verified["transaction_read_only"], "on")
        self.assertIs(verified["statement_timeout_is_two_seconds"], True)

        claims = verify_signed_context_attestation(
            attestation_a,
            trusted_context_issuers={self.issuer_id: {self.key_id: self.public_pem}},
            expected_audience=self.audience,
            expected_run_id="run-live",
            expected_principal_id=identity_a.principal_id,
            expected_tenant_id=identity_a.tenant_id,
            expected_tool="lookup_order",
            expected_arguments_sha256=hashlib.sha256(canonical_json(arguments)).hexdigest(),
            expected_policy_sha256=self.policy_sha256,
        )
        self.assertEqual(claims["context"]["verified"]["customer_id"], "C-77")

    def test_multiple_matching_source_rows_fail_closed(self):
        self.connection.execute(
            f"INSERT INTO public.{self.table} "
            "(order_id, customer_id, principal_id, tenant_id, run_id, tool) "
            "VALUES (%s, %s, %s, %s, %s, %s), (%s, %s, %s, %s, %s, %s)",
            (
                "ORD-DUP-1042", "C-99", "support-agent-a", "tenant-a", "run-live", "lookup_order",
                "ORD-DUP-1042", "C-100", "support-agent-a", "tenant-a", "run-live", "lookup_order",
            ),
        )
        issuer = self._issuer()
        with self.assertRaises(SourceContextAmbiguous):
            issuer.issue(
                identity=AuthenticatedSourceIdentity("support-agent-a", "tenant-a"),
                run_id="run-live",
                tool="lookup_order",
                arguments={"order_id": "ORD-DUP-1042"},
            )

    def test_postgres_enforces_read_only_even_for_side_effecting_select(self):
        self.connection.execute(f"CREATE SEQUENCE public.{self.sequence} START 100")
        issuer = self._issuer(
            query=(
                f"SELECT nextval('public.{self.sequence}')::text AS sequence_value, "
                "%(principal_id)s AS principal_id, %(tenant_id)s AS tenant_id, "
                "%(run_id)s AS run_id, %(tool)s AS tool"
            )
        )
        with self.assertRaises(SourceContextIssuerError):
            issuer.issue(
                identity=AuthenticatedSourceIdentity("support-agent-a", "tenant-a"),
                run_id="run-live",
                tool="lookup_order",
                arguments={},
            )
        state = self.connection.execute(
            f"SELECT last_value, is_called FROM public.{self.sequence}"
        ).fetchone()
        self.assertEqual(state, (100, False))


if __name__ == "__main__":
    unittest.main()
