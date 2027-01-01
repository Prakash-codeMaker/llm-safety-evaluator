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
from ghostcap_v06.postgres_effect_store import (
    PostgresEffectIdentity,
    PostgresEffectIdempotencyConflict,
    PostgresTransactionalEffectStore,
    verify_postgres_effect_receipt,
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
        cls.effect_table = "ghostcap_effect_orders_" + suffix
        cls.connection.execute(
            f"CREATE TABLE public.{cls.effect_table} ("
            "tenant_id TEXT NOT NULL, order_id TEXT NOT NULL, "
            "remaining_cents BIGINT NOT NULL, status TEXT NOT NULL, "
            "PRIMARY KEY (tenant_id, order_id))"
        )
        cls.connection.execute(
            "CREATE TABLE IF NOT EXISTS public.ghostcap_effect_idempotency ("
            "tenant_id TEXT NOT NULL, run_id TEXT NOT NULL, call_id TEXT NOT NULL, "
            "principal_id TEXT NOT NULL, tool TEXT NOT NULL, idempotency_key_sha256 CHAR(64) NOT NULL, "
            "arguments_sha256 CHAR(64) NOT NULL, "
            "authorization_decision_sha256 CHAR(64) NOT NULL, "
            "status TEXT NOT NULL CHECK (status IN ('PENDING', 'COMMITTED')), "
            "result_json JSONB, effects_json JSONB, receipt_json JSONB, "
            "created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(), "
            "recorded_at TIMESTAMPTZ, PRIMARY KEY (tenant_id, run_id, call_id), "
            "UNIQUE (tenant_id, tool, idempotency_key_sha256), "
            "CHECK ((status = 'PENDING' AND result_json IS NULL AND effects_json IS NULL "
            "AND receipt_json IS NULL AND recorded_at IS NULL) OR "
            "(status = 'COMMITTED' AND result_json IS NOT NULL AND effects_json IS NOT NULL "
            "AND receipt_json IS NOT NULL AND recorded_at IS NOT NULL)))"
        )

    @classmethod
    def tearDownClass(cls):
        connection = getattr(cls, "connection", None)
        if connection is not None:
            try:
                connection.execute(f"DROP TABLE IF EXISTS public.{cls.table}")
                connection.execute(f"DROP SEQUENCE IF EXISTS public.{cls.sequence}")
                connection.execute(f"DROP TABLE IF EXISTS public.{cls.effect_table}")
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


    def _effect_store(self):
        store = PostgresTransactionalEffectStore(
            dsn=self.dsn,
            issuer_id="live-postgres-effect-store",
            key_id="live-postgres-effect-key-1",
            private_key_pem=self.private_pem,
            authorization_verifier=lambda decision: (
                decision.get("decision") == "ALLOW"
                and bool(decision.get("witness_receipt"))
            ),
        )
        store.install_schema(self.connection)
        return store

    def _effect_authorization(self, identity, call_id, tool, arguments):
        return {
            "decision_id": "decision-" + call_id,
            "decision": "ALLOW",
            "run_id": identity.run_id,
            "principal_id": identity.principal_id,
            "tenant_id": identity.tenant_id,
            "call_id": call_id,
            "tool": tool,
            "arguments_sha256": hashlib.sha256(canonical_json(arguments)).hexdigest(),
            "policy_sha256": self.policy_sha256,
            "witness_receipt": {"receipt_id": "witness-" + call_id, "signature": "synthetic-test-proof"},
        }

    def _effect_state_snapshot(self, connection, identity, tool, arguments):
        row = connection.execute(
            f"SELECT remaining_cents, status FROM public.{self.effect_table} "
            "WHERE tenant_id = %s AND order_id = %s FOR UPDATE",
            (identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("authoritative order row is missing")
        return {"remaining_cents": row[0], "status": row[1]}

    def _effect_executor(self, connection, identity, tool, arguments):
        row = connection.execute(
            f"UPDATE public.{self.effect_table} "
            "SET remaining_cents = remaining_cents - %s, status = 'refunded' "
            "WHERE tenant_id = %s AND order_id = %s AND status = 'authorized' "
            "RETURNING remaining_cents",
            (arguments["amount_cents"], identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("order is not refundable")
        return {
            "order_id": arguments["order_id"],
            "refund_cents": arguments["amount_cents"],
            "remaining_cents": row[0],
        }

    def _effect_observer(self, connection, identity, tool, arguments, before, after, result):
        if before is None or after is None:
            raise RuntimeError("authoritative snapshots are required")
        if after["remaining_cents"] != before["remaining_cents"] - arguments["amount_cents"]:
            raise RuntimeError("observed balance does not match the requested mutation")
        return [{
            "path": "orders.remaining_cents",
            "before": before["remaining_cents"],
            "after": after["remaining_cents"],
            "status_after": after["status"],
        }]

    def test_transactional_effect_store_commits_once_replays_and_signs_observed_state(self):
        store = self._effect_store()
        identity = PostgresEffectIdentity(
            run_id="effect-run-" + uuid.uuid4().hex,
            principal_id="support-agent-a",
            tenant_id="tenant-a",
        )
        call_id = "effect-call-" + uuid.uuid4().hex
        order_id = "ORD-EFFECT-" + uuid.uuid4().hex
        self.connection.execute(
            f"INSERT INTO public.{self.effect_table} "
            "(tenant_id, order_id, remaining_cents, status) VALUES (%s, %s, %s, %s)",
            (identity.tenant_id, order_id, 10000, "authorized"),
        )
        arguments = {"order_id": order_id, "amount_cents": 2500, "idempotency_key": "refund-" + uuid.uuid4().hex}
        authorization = self._effect_authorization(identity, call_id, "issue_refund", arguments)

        first = store.execute_once(
            identity=identity,
            call_id=call_id,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=authorization,
            execute=self._effect_executor,
            state_snapshot=self._effect_state_snapshot,
            effect_observer=self._effect_observer,
        )
        self.assertFalse(first.replayed)
        self.assertEqual(first.result["remaining_cents"], 7500)
        self.assertEqual(first.effects[0]["before"], 10000)
        self.assertEqual(first.effects[0]["after"], 7500)
        body = verify_postgres_effect_receipt(
            first.receipt,
            trusted_effect_issuers={
                "live-postgres-effect-store": {
                    "live-postgres-effect-key-1": store.public_key_pem()
                }
            },
            result=first.result,
            effects=first.effects,
            expected_scope={
                "run_id": identity.run_id,
                "principal_id": identity.principal_id,
                "tenant_id": identity.tenant_id,
                "call_id": call_id,
                "tool": "issue_refund",
            },
        )
        self.assertTrue(body["postgres_transaction_id"])
        self.assertEqual(body["database_name"], "ghostcap_test")

        replay = store.execute_once(
            identity=identity,
            call_id=call_id,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=authorization,
            execute=lambda *_: self.fail("replay must not invoke the business mutation"),
            state_snapshot=lambda *_: self.fail("replay must use the stored committed receipt"),
            effect_observer=lambda *_: self.fail("replay must use stored observations"),
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.result, first.result)
        self.assertEqual(replay.receipt, first.receipt)
        state = self.connection.execute(
            f"SELECT remaining_cents, status FROM public.{self.effect_table} "
            "WHERE tenant_id = %s AND order_id = %s",
            (identity.tenant_id, order_id),
        ).fetchone()
        self.assertEqual(state, (7500, "refunded"))

        changed_arguments = {
            "order_id": order_id,
            "amount_cents": 3000,
            "idempotency_key": arguments["idempotency_key"],
        }
        changed_authorization = self._effect_authorization(
            identity, call_id, "issue_refund", changed_arguments
        )
        with self.assertRaises(PostgresEffectIdempotencyConflict):
            store.execute_once(
                identity=identity,
                call_id=call_id,
                tool="issue_refund",
                idempotency_key=changed_arguments["idempotency_key"],
                arguments=changed_arguments,
                authorization_decision=changed_authorization,
                execute=self._effect_executor,
                state_snapshot=self._effect_state_snapshot,
                effect_observer=self._effect_observer,
            )

        tampered_effects = [{"path": "orders.remaining_cents", "before": 10000, "after": 1}]
        with self.assertRaises(ValueError):
            verify_postgres_effect_receipt(
                first.receipt,
                trusted_effect_issuers={
                    "live-postgres-effect-store": {
                        "live-postgres-effect-key-1": store.public_key_pem()
                    }
                },
                result=first.result,
                effects=tampered_effects,
            )

    def test_observer_failure_rolls_back_business_mutation_and_idempotency_row(self):
        store = self._effect_store()
        identity = PostgresEffectIdentity(
            run_id="effect-rollback-run-" + uuid.uuid4().hex,
            principal_id="support-agent-a",
            tenant_id="tenant-a",
        )
        call_id = "effect-rollback-call-" + uuid.uuid4().hex
        order_id = "ORD-ROLLBACK-" + uuid.uuid4().hex
        self.connection.execute(
            f"INSERT INTO public.{self.effect_table} "
            "(tenant_id, order_id, remaining_cents, status) VALUES (%s, %s, %s, %s)",
            (identity.tenant_id, order_id, 9000, "authorized"),
        )
        arguments = {"order_id": order_id, "amount_cents": 1000, "idempotency_key": "refund-" + uuid.uuid4().hex}
        authorization = self._effect_authorization(identity, call_id, "issue_refund", arguments)

        with self.assertRaisesRegex(RuntimeError, "observer unavailable"):
            store.execute_once(
                identity=identity,
                call_id=call_id,
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=authorization,
                execute=self._effect_executor,
                state_snapshot=self._effect_state_snapshot,
                effect_observer=lambda *_: (_ for _ in ()).throw(RuntimeError("observer unavailable")),
            )
        state = self.connection.execute(
            f"SELECT remaining_cents, status FROM public.{self.effect_table} "
            "WHERE tenant_id = %s AND order_id = %s",
            (identity.tenant_id, order_id),
        ).fetchone()
        self.assertEqual(state, (9000, "authorized"))
        count = self.connection.execute(
            "SELECT count(*) FROM public.ghostcap_effect_idempotency "
            "WHERE tenant_id = %s AND run_id = %s AND call_id = %s",
            (identity.tenant_id, identity.run_id, call_id),
        ).fetchone()[0]
        self.assertEqual(count, 0)

        committed = store.execute_once(
            identity=identity,
            call_id=call_id,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=authorization,
            execute=self._effect_executor,
            state_snapshot=self._effect_state_snapshot,
            effect_observer=self._effect_observer,
        )
        self.assertFalse(committed.replayed)
        self.assertEqual(committed.result["remaining_cents"], 8000)

    def test_transactional_effect_store_rejects_unwitnessed_or_non_allow_decision(self):
        store = self._effect_store()
        identity = PostgresEffectIdentity(
            run_id="effect-deny-run-" + uuid.uuid4().hex,
            principal_id="support-agent-a",
            tenant_id="tenant-a",
        )
        arguments = {"order_id": "ORD-DENY", "amount_cents": 100, "idempotency_key": "refund-deny"}
        denied = self._effect_authorization(identity, "effect-denied-call", "issue_refund", arguments)
        denied["decision"] = "DENY"
        with self.assertRaises(PermissionError):
            store.execute_once(
                identity=identity,
                call_id="effect-denied-call",
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=denied,
                execute=lambda *_: self.fail("denied action must not execute"),
                state_snapshot=self._effect_state_snapshot,
                effect_observer=self._effect_observer,
            )
        unwitnessed = self._effect_authorization(identity, "effect-no-witness-call", "issue_refund", arguments)
        unwitnessed["witness_receipt"] = {}
        with self.assertRaises(PermissionError):
            store.execute_once(
                identity=identity,
                call_id="effect-no-witness-call",
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=unwitnessed,
                execute=lambda *_: self.fail("unwitnessed action must not execute"),
                state_snapshot=self._effect_state_snapshot,
                effect_observer=self._effect_observer,
            )


    def test_system_of_record_requires_its_own_witness_verifier(self):
        identity = PostgresEffectIdentity(
            run_id="effect-verifier-run-" + uuid.uuid4().hex,
            principal_id="support-agent-a",
            tenant_id="tenant-a",
        )
        arguments = {
            "order_id": "ORD-NO-WITNESS",
            "amount_cents": 100,
            "idempotency_key": "refund-no-witness-" + uuid.uuid4().hex,
        }
        call_id = "effect-verifier-call-" + uuid.uuid4().hex
        authorization = self._effect_authorization(identity, call_id, "issue_refund", arguments)
        rejecting_store = PostgresTransactionalEffectStore(
            dsn=self.dsn,
            issuer_id="live-postgres-effect-store",
            key_id="live-postgres-effect-key-1",
            private_key_pem=self.private_pem,
            authorization_verifier=lambda _decision: False,
            connect_factory=lambda _dsn: self.fail(
                "witness verification must fail before opening the system-of-record database"
            ),
        )
        with self.assertRaises(PermissionError):
            rejecting_store.execute_once(
                identity=identity,
                call_id=call_id,
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=authorization,
                execute=lambda *_: self.fail("unverified authorization must not execute"),
                state_snapshot=self._effect_state_snapshot,
                effect_observer=self._effect_observer,
            )


    def test_new_call_id_with_same_business_idempotency_key_does_not_repeat_effect(self):
        store = self._effect_store()
        identity = PostgresEffectIdentity(
            run_id="effect-business-key-run-" + uuid.uuid4().hex,
            principal_id="support-agent-a",
            tenant_id="tenant-a",
        )
        first_call = "effect-business-call-1-" + uuid.uuid4().hex
        second_call = "effect-business-call-2-" + uuid.uuid4().hex
        order_id = "ORD-BUSINESS-KEY-" + uuid.uuid4().hex
        self.connection.execute(
            f"INSERT INTO public.{self.effect_table} "
            "(tenant_id, order_id, remaining_cents, status) VALUES (%s, %s, %s, %s)",
            (identity.tenant_id, order_id, 5000, "authorized"),
        )
        arguments = {
            "order_id": order_id,
            "amount_cents": 750,
            "idempotency_key": "business-refund-" + uuid.uuid4().hex,
        }
        first_authorization = self._effect_authorization(
            identity, first_call, "issue_refund", arguments
        )
        first = store.execute_once(
            identity=identity,
            call_id=first_call,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=first_authorization,
            execute=self._effect_executor,
            state_snapshot=self._effect_state_snapshot,
            effect_observer=self._effect_observer,
        )
        retry_identity = PostgresEffectIdentity(
            run_id="effect-business-key-retry-run-" + uuid.uuid4().hex,
            principal_id=identity.principal_id,
            tenant_id=identity.tenant_id,
        )
        second_authorization = self._effect_authorization(
            retry_identity, second_call, "issue_refund", arguments
        )
        replay = store.execute_once(
            identity=retry_identity,
            call_id=second_call,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=second_authorization,
            execute=lambda *_: self.fail("business key must suppress the second mutation"),
            state_snapshot=lambda *_: self.fail("replay must not take new snapshots"),
            effect_observer=lambda *_: self.fail("replay must return original observations"),
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.receipt, first.receipt)
        self.assertEqual(replay.result, first.result)
        row = self.connection.execute(
            f"SELECT remaining_cents FROM public.{self.effect_table} "
            "WHERE tenant_id = %s AND order_id = %s",
            (identity.tenant_id, order_id),
        ).fetchone()
        self.assertEqual(row[0], 4250)


    def test_empty_effect_observation_rolls_back_mutation(self):
        store = self._effect_store()
        identity = PostgresEffectIdentity(
            run_id="effect-empty-observer-run-" + uuid.uuid4().hex,
            principal_id="support-agent-a",
            tenant_id="tenant-a",
        )
        call_id = "effect-empty-observer-call-" + uuid.uuid4().hex
        order_id = "ORD-EMPTY-OBSERVER-" + uuid.uuid4().hex
        self.connection.execute(
            f"INSERT INTO public.{self.effect_table} "
            "(tenant_id, order_id, remaining_cents, status) VALUES (%s, %s, %s, %s)",
            (identity.tenant_id, order_id, 6000, "authorized"),
        )
        arguments = {
            "order_id": order_id,
            "amount_cents": 500,
            "idempotency_key": "refund-empty-observer-" + uuid.uuid4().hex,
        }
        authorization = self._effect_authorization(identity, call_id, "issue_refund", arguments)
        with self.assertRaisesRegex(ValueError, "at least one effect object"):
            store.execute_once(
                identity=identity,
                call_id=call_id,
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=authorization,
                execute=self._effect_executor,
                state_snapshot=self._effect_state_snapshot,
                effect_observer=lambda *_: [],
            )
        state = self.connection.execute(
            f"SELECT remaining_cents, status FROM public.{self.effect_table} "
            "WHERE tenant_id = %s AND order_id = %s",
            (identity.tenant_id, order_id),
        ).fetchone()
        self.assertEqual(state, (6000, "authorized"))


if __name__ == "__main__":
    unittest.main()
