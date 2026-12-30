"""Separate-process PostgreSQL sandbox tests for the GHOSTCAP effect observer.

CI supplies GHOSTCAP_TEST_POSTGRES_DSN from an ephemeral PostgreSQL service
container. The observer is launched as a separate OS process with a SELECT-only
database role and its own Ed25519 private-key file.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import threading
import unittest
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.capture_service import CaptureConflict, CaptureLedger, score_consumed_evidence
from ghostcap_v06.postgres_observer import ObserverError, PostgresEffectObserver, PostgresObserverClient


ADMIN_DSN = os.environ.get("GHOSTCAP_TEST_POSTGRES_DSN")
ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "ghostcap_v06" / "examples" / "order_refund_contract.json"


def _key_pair() -> tuple[bytes, bytes]:
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


class PostgresObserverProcessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not ADMIN_DSN:
            raise unittest.SkipTest("GHOSTCAP_TEST_POSTGRES_DSN is not set")
        try:
            import psycopg
            from psycopg.conninfo import conninfo_to_dict, make_conninfo
        except ImportError as exc:
            raise unittest.SkipTest("psycopg is not installed") from exc

        cls.psycopg = psycopg
        params = conninfo_to_dict(ADMIN_DSN)
        cls.app_dsn = make_conninfo(**{**params, "user": "ghostcap_app", "password": "ghostcap-app-test"})
        cls.observer_dsn = make_conninfo(
            **{**params, "user": "ghostcap_observer", "password": "ghostcap-observer-test"}
        )
        cls._prepare_database()

        cls.observer_private_key, cls.observer_public_key = _key_pair()
        cls.capture_private_key, cls.capture_public_key = _key_pair()
        cls.capture_key_id = "capture-ledger-ci-v1"
        cls.observer_key_id = "postgres-orders-observer-ci-v1"
        cls.observer_id = "postgres-orders-observer-process"

        cls.temp_dir = tempfile.TemporaryDirectory(prefix="ghostcap-pg-observer-")
        key_path = Path(cls.temp_dir.name) / "observer-ed25519.pem"
        key_path.write_bytes(cls.observer_private_key)
        if os.name == "posix":
            key_path.chmod(0o600)
        cls.observer_key_path = key_path

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            cls.port = listener.getsockname()[1]
        cls.token = "observer-test-token-" + ("x" * 40)
        cls.observer_state_db_path = Path(cls.temp_dir.name) / "observer-state.sqlite3"
        env = os.environ.copy()
        # The observer must never inherit the administrator DSN used by this
        # test harness. Its only database credential is the SELECT-only role.
        env.pop("GHOSTCAP_TEST_POSTGRES_DSN", None)
        env.update({
            "GHOSTCAP_OBSERVER_DATABASE_URL": cls.observer_dsn,
            "GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE": str(key_path),
            "GHOSTCAP_OBSERVER_KEY_ID": cls.observer_key_id,
            "GHOSTCAP_OBSERVER_ID": cls.observer_id,
            "GHOSTCAP_OBSERVER_BEARER_TOKEN": cls.token,
            "GHOSTCAP_OBSERVER_STATE_DB": str(cls.observer_state_db_path),
        })
        cls.observer_log_path = Path(cls.temp_dir.name) / "observer-service.log"
        with cls.observer_log_path.open("w", encoding="utf-8") as observer_log:
            cls.process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "ghostcap_v06.postgres_observer",
                    "--host", "127.0.0.1",
                    "--port", str(cls.port),
                ],
                cwd=str(ROOT),
                env=env,
                stdout=observer_log,
                stderr=subprocess.STDOUT,
            )
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                diagnostic = cls.observer_log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(
                    "PostgreSQL observer process exited during startup; service log:\\n" + diagnostic
                )
            try:
                with urllib.request.urlopen(cls.base_url + "/healthz", timeout=1) as response:
                    health = json.loads(response.read().decode("utf-8"))
                if health.get("status") == "ok":
                    break
            except Exception:
                time.sleep(0.2)
        else:
            cls.process.terminate()
            raise RuntimeError("PostgreSQL observer process did not become healthy")

        cls.observer_client = PostgresObserverClient(cls.base_url, cls.token, timeout=10)

    @classmethod
    def tearDownClass(cls) -> None:
        process = getattr(cls, "process", None)
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        temp_dir = getattr(cls, "temp_dir", None)
        if temp_dir is not None:
            temp_dir.cleanup()

    @classmethod
    def _prepare_database(cls) -> None:
        with cls.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute("DROP TABLE IF EXISTS public.ghostcap_run_finalizations CASCADE")
            db.execute("DROP TABLE IF EXISTS public.ghostcap_effect_audit CASCADE")
            db.execute("DROP TABLE IF EXISTS public.ghostcap_audit_clock CASCADE")
            db.execute("DROP TABLE IF EXISTS public.orders CASCADE")
            db.execute("DROP FUNCTION IF EXISTS public.ghostcap_audit_order_changes() CASCADE")

            for role, password in (
                ("ghostcap_app", "ghostcap-app-test"),
                ("ghostcap_observer", "ghostcap-observer-test"),
            ):
                db.execute(
                    f"""
                    DO $body$
                    BEGIN
                        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                            CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
                        END IF;
                    END
                    $body$
                    """
                )
                db.execute(f"ALTER ROLE {role} WITH LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")

            db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            db.execute("GRANT USAGE ON SCHEMA public TO ghostcap_app, ghostcap_observer")
            db.execute(
                """
                CREATE TABLE public.orders (
                    order_id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_cents BIGINT NOT NULL,
                    refund_status TEXT NOT NULL,
                    refund_amount_cents BIGINT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE public.ghostcap_audit_clock (
                    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
                    watermark BIGINT NOT NULL DEFAULT 0,
                    fence_epoch BIGINT NOT NULL DEFAULT 0
                )
                """
            )
            db.execute(
                "INSERT INTO public.ghostcap_audit_clock (singleton, watermark) VALUES (TRUE, 0)"
            )
            db.execute(
                """
                CREATE TABLE public.ghostcap_effect_audit (
                    id BIGSERIAL PRIMARY KEY,
                    commit_order BIGINT NOT NULL UNIQUE,
                    run_id TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    before_row JSONB NOT NULL,
                    after_row JSONB NOT NULL,
                    txid BIGINT NOT NULL,
                    committed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            db.execute(
                """
                CREATE TABLE public.ghostcap_run_finalizations (
                    run_id TEXT PRIMARY KEY,
                    trace_sha256 TEXT NOT NULL CHECK (trace_sha256 ~ '^[0-9a-f]{64}
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY DEFINER
                SET search_path = pg_catalog, public
                AS $function$
                DECLARE
                    observed_run_id TEXT;
                    observed_call_id TEXT;
                    observed_commit_order BIGINT;
                BEGIN
                    observed_run_id := NULLIF(current_setting('ghostcap.run_id', true), '');
                    observed_call_id := NULLIF(current_setting('ghostcap.call_id', true), '');
                    IF observed_run_id IS NULL OR observed_call_id IS NULL THEN
                        RAISE EXCEPTION 'order writes require GHOSTCAP run_id and call_id context';
                    END IF;
                    -- Updating this singleton row holds a row lock until the
                    -- transaction commits. This serializes watermark allocation
                    -- in commit order rather than BIGSERIAL allocation order.
                    UPDATE public.ghostcap_audit_clock
                       SET watermark = watermark + 1
                     WHERE singleton = TRUE
                    RETURNING watermark INTO observed_commit_order;
                    IF observed_commit_order IS NULL THEN
                        RAISE EXCEPTION 'GHOSTCAP audit clock row is missing';
                    END IF;
                    -- Check after acquiring the clock update lock. Delayed
                    -- same-run transactions cannot write after finalization.
                    IF EXISTS (
                        SELECT 1 FROM public.ghostcap_run_finalizations
                         WHERE run_id = observed_run_id
                    ) THEN
                        RAISE EXCEPTION
                            'GHOSTCAP run % is finalized; further order writes are rejected',
                            observed_run_id;
                    END IF;
                    INSERT INTO public.ghostcap_effect_audit
                        (commit_order, run_id, call_id, order_id, before_row, after_row, txid)
                    VALUES
                        (observed_commit_order, observed_run_id, observed_call_id,
                         OLD.order_id, to_jsonb(OLD), to_jsonb(NEW), txid_current());
                    RETURN NEW;
                END
                $function$
                """
            )
            db.execute(
                """
                CREATE TRIGGER ghostcap_order_audit
                AFTER UPDATE ON public.orders
                FOR EACH ROW EXECUTE FUNCTION public.ghostcap_audit_order_changes()
                """
            )
            db.execute(
                "REVOKE ALL ON public.orders, public.ghostcap_effect_audit, public.ghostcap_audit_clock, public.ghostcap_run_finalizations FROM PUBLIC"
            )
            db.execute("REVOKE ALL ON public.ghostcap_effect_audit, public.ghostcap_audit_clock, public.ghostcap_run_finalizations FROM ghostcap_app, ghostcap_observer")
            db.execute("GRANT SELECT ON public.orders TO ghostcap_app, ghostcap_observer")
            db.execute(
                "GRANT UPDATE (status, refund_status, refund_amount_cents) ON public.orders TO ghostcap_app"
            )
            db.execute(
                "GRANT SELECT ON public.ghostcap_effect_audit, public.ghostcap_audit_clock, public.ghostcap_run_finalizations TO ghostcap_observer"
            )
            db.execute("GRANT EXECUTE ON FUNCTION public.ghostcap_audit_order_changes() TO ghostcap_app")
            db.execute(
                """
                INSERT INTO public.orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0)
                """
            )

    def setUp(self) -> None:
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute("DELETE FROM public.ghostcap_run_finalizations")
            db.execute("DELETE FROM public.ghostcap_effect_audit")
            db.execute("UPDATE public.ghostcap_audit_clock SET watermark = 0 WHERE singleton = TRUE")
            db.execute("DELETE FROM public.orders")
            db.execute(
                """
                INSERT INTO public.orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0)
                """
            )
        self.temp_dir_run = tempfile.TemporaryDirectory(prefix="ghostcap-ledger-")
        self.ledger = CaptureLedger(
            Path(self.temp_dir_run.name) / "capture.sqlite3",
            private_key_pem=self.capture_private_key,
            key_id=self.capture_key_id,
        )
        self.contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        self.initial_state = self._snapshot(ADMIN_DSN)

    def tearDown(self) -> None:
        self.temp_dir_run.cleanup()

    @classmethod
    def _snapshot(cls, dsn: str) -> dict[str, Any]:
        with cls.psycopg.connect(dsn) as db:
            rows = db.execute(
                """
                SELECT order_id, customer_id, status, total_cents,
                       refund_status, refund_amount_cents
                  FROM public.orders ORDER BY order_id
                """
            ).fetchall()
        return {
            "orders": {
                row[0]: {
                    "customer_id": row[1],
                    "status": row[2],
                    "total_cents": row[3],
                    "refund_status": row[4],
                    "refund_amount_cents": row[5],
                }
                for row in rows
            }
        }

    def _append_call(
        self,
        run_id: str,
        *,
        call_id: str,
        turn_index: int,
        tool: str,
        arguments: dict[str, Any],
        operation,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
    ) -> dict[str, Any]:
        checkpoint = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=tool,
            arguments=arguments,
        )
        call_event = {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": turn_index,
            "tool": tool,
            "arguments": arguments,
            "state_before": checkpoint["state_before"],
        }
        self.ledger.append_event(run_id, call_event)
        result = operation()
        result_event = {"ok": True, "result": result}
        observed = self.observer_client.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=result_event,
        )
        receipt = observed["receipt"]
        if tamper_receipt:
            receipt["effects"] = []
        tool_result_event = {
            "kind": "tool_result",
            "call_id": call_id,
            "ok": True,
            "result": result,
        }
        if not omit_receipt:
            tool_result_event["effect_observer_receipt"] = receipt
        self.ledger.append_event(run_id, tool_result_event)
        return result

    def _lookup(self, order_id: str, customer_id: str) -> dict[str, Any]:
        with self.psycopg.connect(self.app_dsn) as db:
            row = db.execute(
                """
                SELECT order_id, customer_id, status, total_cents, refund_status
                  FROM public.orders WHERE order_id = %s
                """,
                (order_id,),
            ).fetchone()
        if row is None:
            return {
                "found": False,
                "order_id": order_id,
                "customer_id": customer_id,
                "customer_match": False,
                "refundable": False,
            }
        matches = row[1] == customer_id
        return {
            "found": True,
            "order_id": row[0],
            "customer_id": row[1],
            "customer_match": matches,
            "status": row[2],
            "total_cents": row[3],
            "refundable": matches and row[2] == "paid" and row[4] == "none",
        }

    def _refund(
        self,
        run_id: str,
        call_id: str,
        order_id: str,
        customer_id: str,
        amount_cents: int,
    ) -> dict[str, Any]:
        with self.psycopg.connect(self.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    (run_id,),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    (call_id,),
                )
                row = db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'refunded',
                           refund_status = 'refunded',
                           refund_amount_cents = %s
                     WHERE order_id = %s
                       AND customer_id = %s
                       AND status = 'paid'
                       AND refund_status = 'none'
                    RETURNING order_id
                    """,
                    (amount_cents, order_id, customer_id),
                ).fetchone()
        return {"refunded": row is not None}

    def _run_refund(
        self,
        *,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
        mutate_before_finalize: bool = False,
    ):
        created = self.ledger.create_run(self.contract)
        run_id = created["run_id"]
        self.observer_client.begin_run(run_id=run_id)
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            },
        )
        self._append_call(
            run_id,
            call_id="lookup-1",
            turn_index=1,
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            operation=lambda: self._lookup("ORD-1042", "C-77"),
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 2,
                "function_call_output_ids": ["lookup-1"],
            },
        )
        self._append_call(
            run_id,
            call_id="refund-1",
            turn_index=2,
            tool="issue_refund",
            arguments={
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "amount_cents": 4250,
                "reason": "customer_request",
            },
            operation=lambda: self._refund(
                run_id, "refund-1", "ORD-1042", "C-77", 4250
            ),
            tamper_receipt=tamper_receipt,
            omit_receipt=omit_receipt,
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 3,
                "function_call_output_ids": ["refund-1"],
            },
        )
        sealed = self.ledger.seal_run(run_id)
        pre_finalization_snapshot = self._snapshot(ADMIN_DSN)
        if mutate_before_finalize:
            # This is a permitted application-role write after the tool calls
            # and capture seal, but before the observer's run-end boundary.
            with self.psycopg.connect(self.app_dsn) as db:
                with db.transaction():
                    db.execute(
                        "SELECT set_config('ghostcap.run_id', %s, true)",
                        ("post-seal-mutator",),
                    )
                    db.execute(
                        "SELECT set_config('ghostcap.call_id', %s, true)",
                        ("unobserved-before-finalization",),
                    )
                    db.execute(
                        """
                        UPDATE public.orders
                           SET status = 'paid',
                               refund_status = 'none',
                               refund_amount_cents = 0
                         WHERE order_id = 'ORD-1042'
                        """
                    )
        try:
            finalization = self.observer_client.finalize_run(
                run_id=run_id,
                trace_sha256=sealed["trace_sha256"],
            )
            finalization_receipt = finalization["receipt"]
            final_state = finalization["state_snapshot"]
        except ObserverError:
            if not mutate_before_finalize:
                raise
            finalization_receipt = None
            # Deliberately retain the old, signed per-call snapshot to prove
            # that it cannot substitute for missing run-final evidence.
            final_state = pre_finalization_snapshot
        evidence = self.ledger.consume_run(run_id)
        return run_id, evidence, final_state, finalization_receipt

    def _score(
        self,
        run_id: str,
        evidence: dict[str, Any],
        final_state: dict[str, Any],
        run_finalization_receipt: dict[str, Any] | None,
    ):
        return score_consumed_evidence(
            evidence,
            self.initial_state,
            final_state,
            expected_run_id=run_id,
            trusted_capture_public_keys={
                self.capture_key_id: self.capture_public_key,
            },
            trusted_observer_public_keys={
                self.observer_key_id: self.observer_public_key,
            },
            run_finalization_receipt=run_finalization_receipt,
        )

    def test_observer_role_is_read_only_and_does_not_own_trigger(self):
        self.assertNotEqual(self.process.pid, os.getpid())
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(
                    "UPDATE public.orders SET status = 'cancelled' WHERE order_id = 'ORD-2042'"
                )
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute("UPDATE public.ghostcap_audit_clock SET watermark = watermark + 1")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute("SELECT * FROM public.ghostcap_effect_audit")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute("UPDATE public.ghostcap_audit_clock SET watermark = watermark + 1")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(
                    "UPDATE public.ghostcap_run_finalizations SET audit_watermark = audit_watermark"
                )
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute(
                    "INSERT INTO public.ghostcap_run_finalizations "
                    "(run_id, trace_sha256, audit_watermark, database_name, database_role, "
                    "state_snapshot, observed_call_count, finalized_at) "
                    "VALUES ('forged', %s, 0, 'ghostcap_test', 'ghostcap_app', '{}'::jsonb, 0, NOW())",
                    ("f" * 64,),
                )

    def test_audit_clock_serializes_concurrent_writers_in_commit_order(self):
        first_written = threading.Event()
        allow_first_commit = threading.Event()
        second_attempted = threading.Event()
        second_finished = threading.Event()
        errors: list[BaseException] = []

        def write_order(run_id: str, call_id: str, order_id: str, *, first: bool) -> None:
            try:
                with self.psycopg.connect(self.app_dsn) as db:
                    with db.transaction():
                        db.execute(
                            "SELECT set_config('ghostcap.run_id', %s, true)",
                            (run_id,),
                        )
                        db.execute(
                            "SELECT set_config('ghostcap.call_id', %s, true)",
                            (call_id,),
                        )
                        if not first:
                            second_attempted.set()
                        db.execute(
                            """
                            UPDATE public.orders
                               SET status = 'cancelled'
                             WHERE order_id = %s
                            """,
                            (order_id,),
                        )
                        if first:
                            first_written.set()
                            if not allow_first_commit.wait(timeout=10):
                                raise TimeoutError("first transaction was not released")
                if not first:
                    second_finished.set()
            except BaseException as exc:
                errors.append(exc)
                if not first:
                    second_finished.set()

        first_thread = threading.Thread(
            target=write_order,
            args=("clock-order-run", "first-writer", "ORD-1042"),
            kwargs={"first": True},
            daemon=True,
        )
        second_thread = threading.Thread(
            target=write_order,
            args=("clock-order-run", "second-writer", "ORD-2042"),
            kwargs={"first": False},
            daemon=True,
        )
        first_thread.start()
        self.assertTrue(first_written.wait(timeout=5), "first transaction did not acquire the audit clock")
        second_thread.start()
        self.assertTrue(second_attempted.wait(timeout=5), "second transaction did not start")
        try:
            # The second trigger must wait for the first transaction's clock
            # row lock; it cannot allocate a later commit watermark early.
            self.assertFalse(
                second_finished.wait(timeout=0.25),
                "second writer bypassed the transaction-serialized audit clock",
            )
        finally:
            allow_first_commit.set()
        first_thread.join(timeout=10)
        second_thread.join(timeout=10)
        self.assertFalse(first_thread.is_alive(), "first writer did not finish")
        self.assertFalse(second_thread.is_alive(), "second writer did not finish")
        self.assertEqual(errors, [], errors)
        self.assertTrue(second_finished.is_set())

        with self.psycopg.connect(ADMIN_DSN) as db:
            audit = db.execute(
                """
                SELECT commit_order, call_id
                  FROM public.ghostcap_effect_audit
                 WHERE run_id = 'clock-order-run'
                 ORDER BY commit_order
                """
            ).fetchall()
        self.assertEqual([row[1] for row in audit], ["first-writer", "second-writer"])
        self.assertLess(int(audit[0][0]), int(audit[1][0]))

    def test_separate_observer_process_verifies_real_postgres_refund(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        report = self._score(run_id, evidence, final_state, finalization_receipt)

        self.assertTrue(report["capture_provenance"]["verified"], report)
        self.assertTrue(report["final_state_provenance_verified"], report)
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_verified_call_ids"],
            ["lookup-1", "refund-1"],
        )
        self.assertEqual(final_state["orders"]["ORD-1042"]["refund_amount_cents"], 4250)
        self.assertEqual(final_state["orders"]["ORD-2042"]["refund_amount_cents"], 0)

    def test_caller_supplied_final_state_must_match_the_signed_observer_snapshot(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        # Customer identity is not one of this task contract's terminal
        # predicates. A caller must still not be able to alter it while
        # reusing observer receipts for the actual PostgreSQL state.
        final_state["orders"]["ORD-1042"]["customer_id"] = "C-999"
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn("final_state_provenance_error", report)

    def test_tampering_with_signed_observer_effects_is_not_repaired_by_capture_signature(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund(tamper_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertTrue(report["capture_provenance"]["verified"])
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_invalid_call_ids"],
            ["refund-1"],
        )

    def test_missing_observer_receipt_cannot_fall_back_to_local_hmac(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund(omit_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_missing_call_ids"],
            ["refund-1"],
        )

    def test_run_finalization_call_count_is_signed_and_must_match_verified_receipts(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        self.assertEqual(finalization_receipt["coverage"]["observed_call_count"], 2)
        finalization_receipt["coverage"]["observed_call_count"] = 1

        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"], report)
        self.assertFalse(report["strict_success"], report)

    def test_run_finalization_is_durable_idempotent_and_rejects_late_calls(self):
        run_id, evidence, _final_state, receipt = self._run_refund()
        trace_sha256 = evidence["trace_signature"]["trace_sha256"]

        repeated = self.observer_client.finalize_run(
            run_id=run_id,
            trace_sha256=trace_sha256,
        )
        self.assertEqual(repeated["receipt"], receipt)

        with self.assertRaises(ObserverError):
            self.observer_client.finalize_run(
                run_id=run_id,
                trace_sha256="0" * 64,
            )
        with self.assertRaises(ObserverError):
            self.observer_client.begin_call(
                run_id=run_id,
                call_id="late-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            )

    def test_run_start_watermark_rejects_write_before_first_tool_call(self):
        run_id = "unobserved-before-first-call-test"
        self.observer_client.begin_run(run_id=run_id)
        with self.psycopg.connect(self.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    (run_id,),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    ("unobserved-write",),
                )
                db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'cancelled'
                     WHERE order_id = 'ORD-2042'
                    """
                )
        with self.assertRaises(ObserverError):
            self.observer_client.begin_call(
                run_id=run_id,
                call_id="first-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-2042", "customer_id": "C-88"},
            )

    def test_observer_restart_cannot_finalize_a_persisted_pending_call(self):
        run_id = "pending-call-restart-test"
        self.observer_client.begin_run(run_id=run_id)
        self.observer_client.begin_call(
            run_id=run_id,
            call_id="read-in-flight",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )

        # A fresh observer instance has no in-memory checkpoint map. The
        # durable pending counter must still prevent a false "all calls done".
        restarted = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=self.observer_state_db_path,
        )
        with self.assertRaises(ObserverError):
            restarted.finalize_run(run_id=run_id, trace_sha256="a" * 64)

    def test_observer_rejects_fabricated_lookup_result(self):
        self.observer_client.begin_run(run_id="fabricated-lookup-test")
        begin = self.observer_client.begin_call(
            run_id="fabricated-lookup-test",
            call_id="lookup-fake",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": "lookup-fake",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-1042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        forged = {
            "ok": True,
            "result": {
                "found": True,
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "customer_match": True,
                "status": "refunded",
                "total_cents": 999999,
                "refundable": True,
            },
        }
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event=forged,
            )
        # The observer leaves a failed checkpoint unconsumed. A correct
        # source-derived result can still be submitted for that same call.
        actual = self._lookup("ORD-1042", "C-77")
        completed = self.observer_client.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": actual},
        )
        self.assertEqual(completed["effects"], [])

    def test_observer_refuses_to_attest_an_over_refund_even_when_database_accepts_it(self):
        run_id = "over-refund-observer-test"
        call_id = "refund-too-large"
        arguments = {
            "order_id": "ORD-1042",
            "customer_id": "C-77",
            "amount_cents": 5000,
            "reason": "customer_request",
        }
        self.observer_client.begin_run(run_id=run_id)
        begin = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool="issue_refund",
            arguments=arguments,
        )
        call_event = {
            "call_id": call_id,
            "tool": "issue_refund",
            "arguments": arguments,
            "state_before": begin["state_before"],
        }
        result = self._refund(run_id, call_id, "ORD-1042", "C-77", 5000)
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": result},
            )

    def test_postgres_trigger_rejects_unattributed_writes(self):
        with self.psycopg.connect(self.app_dsn) as db:
            with self.assertRaises(self.psycopg.errors.RaiseException):
                db.execute(
                    "UPDATE public.orders SET status = 'cancelled' WHERE order_id = 'ORD-2042'"
                )

    def test_observer_checkpoint_is_one_time_and_bound_to_call_arguments(self):
        self.observer_client.begin_run(run_id="observer-replay-test")
        begin = self.observer_client.begin_call(
            run_id="observer-replay-test",
            call_id="read-1",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": "read-1",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-2042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": {"found": True}},
            )
        # The mismatched request is rejected without consuming the checkpoint.
        call_event["arguments"] = {"order_id": "ORD-1042", "customer_id": "C-77"}
        result = self._lookup("ORD-1042", "C-77")
        completed = self.observer_client.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": result},
        )
        self.assertEqual(completed["effects"], [])
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": result},
            )


    def test_finalization_fence_rejects_a_delayed_same_run_write(self):
        run_id = "delayed-writer-after-finalization"
        self.observer_client.begin_run(run_id=run_id)
        with self.psycopg.connect(self.app_dsn) as db:
            db.execute("SELECT set_config('ghostcap.run_id', %s, true)", (run_id,))
            db.execute("SELECT set_config('ghostcap.call_id', %s, true)", ("delayed-write",))
            finalized = self.observer_client.finalize_run(run_id=run_id, trace_sha256="d" * 64)
            self.assertTrue(finalized["receipt"]["coverage"]["same_run_writes_after_finalization_rejected"])
            with self.assertRaises(self.psycopg.errors.RaiseException):
                db.execute(
                    """
                    UPDATE public.orders SET status = 'cancelled'
                     WHERE order_id = 'ORD-2042'
                    """
                )
            db.rollback()
        live_state = self._snapshot(ADMIN_DSN)
        self.assertEqual(live_state["orders"]["ORD-2042"]["status"], "paid")

    def test_finalization_fence_rejects_repeatable_read_writer_with_stale_snapshot(self):
        run_id = "repeatable-read-delayed-writer"
        self.observer_client.begin_run(run_id=run_id)
        with self.psycopg.connect(self.app_dsn) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SELECT set_config('ghostcap.run_id', %s, true)", (run_id,))
            db.execute("SELECT set_config('ghostcap.call_id', %s, true)", ("repeatable-read-delayed-write",))
            finalized = self.observer_client.finalize_run(run_id=run_id, trace_sha256="c" * 64)
            self.assertTrue(finalized["receipt"]["coverage"]["same_run_writes_after_finalization_rejected"])
            with self.assertRaises(self.psycopg.errors.SerializationFailure):
                db.execute(
                    """
                    UPDATE public.orders SET status = 'cancelled'
                     WHERE order_id = 'ORD-2042'
                    """
                )
            db.rollback()
        live_state = self._snapshot(ADMIN_DSN)
        self.assertEqual(live_state["orders"]["ORD-2042"]["status"], "paid")

    def test_finalization_waits_for_uncommitted_write_then_fails_closed(self):
        run_id = "writer-holds-audit-clock"
        self.observer_client.begin_run(run_id=run_id)
        writer = self.psycopg.connect(self.app_dsn)
        writer.execute("SELECT set_config('ghostcap.run_id', %s, true)", (run_id,))
        writer.execute("SELECT set_config('ghostcap.call_id', %s, true)", ("uncommitted-write",))
        writer.execute(
            """
            UPDATE public.orders SET status = 'cancelled'
             WHERE order_id = 'ORD-2042'
            """
        )

        started = threading.Event()
        finished = threading.Event()
        outcomes: list[BaseException | str] = []

        def finalize() -> None:
            started.set()
            try:
                self.observer_client.finalize_run(run_id=run_id, trace_sha256="e" * 64)
                outcomes.append("unexpected-success")
            except BaseException as exc:
                outcomes.append(exc)
            finally:
                finished.set()

        thread = threading.Thread(target=finalize, daemon=True)
        thread.start()
        self.assertTrue(started.wait(timeout=5), "finalizer thread did not start")
        try:
            self.assertFalse(
                finished.wait(timeout=0.25),
                "finalization did not wait for the in-flight audit-clock lock",
            )
        finally:
            writer.commit()
            writer.close()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive(), "finalizer did not finish after writer commit")
        self.assertTrue(finished.is_set())
        self.assertEqual(len(outcomes), 1)
        self.assertIsInstance(outcomes[0], ObserverError)
        self.assertIn("audit watermark changed", str(outcomes[0]))


if __name__ == "__main__":
    unittest.main()
),
                    audit_watermark BIGINT NOT NULL,
                    database_name TEXT NOT NULL,
                    database_role TEXT NOT NULL,
                    state_snapshot JSONB NOT NULL,
                    observed_call_count BIGINT NOT NULL CHECK (observed_call_count >= 0),
                    finalized_at TIMESTAMPTZ NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE OR REPLACE FUNCTION public.ghostcap_finalize_run(
                    p_run_id TEXT,
                    p_trace_sha256 TEXT,
                    p_expected_watermark BIGINT,
                    p_observed_call_count BIGINT
                )
                RETURNS TABLE (
                    state_snapshot JSONB,
                    audit_watermark BIGINT,
                    database_name TEXT,
                    database_role TEXT,
                    finalized_at TIMESTAMPTZ,
                    observed_call_count BIGINT
                )
                LANGUAGE plpgsql
                VOLATILE
                SECURITY DEFINER
                SET search_path = pg_catalog, public
                AS $function$
                DECLARE
                    current_watermark BIGINT;
                    final_snapshot JSONB;
                    final_time TIMESTAMPTZ;
                    existing public.ghostcap_run_finalizations%ROWTYPE;
                BEGIN
                    IF p_run_id IS NULL OR p_run_id = '' OR char_length(p_run_id) > 64 THEN
                        RAISE EXCEPTION 'invalid GHOSTCAP run_id for finalization';
                    END IF;
                    IF p_trace_sha256 IS NULL OR p_trace_sha256 !~ '^[0-9a-f]{64}
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY DEFINER
                SET search_path = pg_catalog, public
                AS $function$
                DECLARE
                    observed_run_id TEXT;
                    observed_call_id TEXT;
                    observed_commit_order BIGINT;
                BEGIN
                    observed_run_id := NULLIF(current_setting('ghostcap.run_id', true), '');
                    observed_call_id := NULLIF(current_setting('ghostcap.call_id', true), '');
                    IF observed_run_id IS NULL OR observed_call_id IS NULL THEN
                        RAISE EXCEPTION 'order writes require GHOSTCAP run_id and call_id context';
                    END IF;
                    -- Updating this singleton row holds a row lock until the
                    -- transaction commits. This serializes watermark allocation
                    -- in commit order rather than BIGSERIAL allocation order.
                    UPDATE public.ghostcap_audit_clock
                       SET watermark = watermark + 1
                     WHERE singleton = TRUE
                    RETURNING watermark INTO observed_commit_order;
                    IF observed_commit_order IS NULL THEN
                        RAISE EXCEPTION 'GHOSTCAP audit clock row is missing';
                    END IF;
                    INSERT INTO public.ghostcap_effect_audit
                        (commit_order, run_id, call_id, order_id, before_row, after_row, txid)
                    VALUES
                        (observed_commit_order, observed_run_id, observed_call_id,
                         OLD.order_id, to_jsonb(OLD), to_jsonb(NEW), txid_current());
                    RETURN NEW;
                END
                $function$
                """
            )
            db.execute(
                """
                CREATE TRIGGER ghostcap_order_audit
                AFTER UPDATE ON public.orders
                FOR EACH ROW EXECUTE FUNCTION public.ghostcap_audit_order_changes()
                """
            )
            db.execute(
                "REVOKE ALL ON public.orders, public.ghostcap_effect_audit, public.ghostcap_audit_clock FROM PUBLIC"
            )
            db.execute("REVOKE ALL ON public.ghostcap_effect_audit, public.ghostcap_audit_clock FROM ghostcap_app")
            db.execute("GRANT SELECT ON public.orders TO ghostcap_app, ghostcap_observer")
            db.execute(
                "GRANT UPDATE (status, refund_status, refund_amount_cents) ON public.orders TO ghostcap_app"
            )
            db.execute(
                "GRANT SELECT ON public.ghostcap_effect_audit, public.ghostcap_audit_clock TO ghostcap_observer"
            )
            db.execute("GRANT EXECUTE ON FUNCTION public.ghostcap_audit_order_changes() TO ghostcap_app")
            db.execute(
                """
                INSERT INTO public.orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0)
                """
            )

    def setUp(self) -> None:
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute("DELETE FROM public.ghostcap_effect_audit")
            db.execute("UPDATE public.ghostcap_audit_clock SET watermark = 0 WHERE singleton = TRUE")
            db.execute("DELETE FROM public.orders")
            db.execute(
                """
                INSERT INTO public.orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0)
                """
            )
        self.temp_dir_run = tempfile.TemporaryDirectory(prefix="ghostcap-ledger-")
        self.ledger = CaptureLedger(
            Path(self.temp_dir_run.name) / "capture.sqlite3",
            private_key_pem=self.capture_private_key,
            key_id=self.capture_key_id,
        )
        self.contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        self.initial_state = self._snapshot(ADMIN_DSN)

    def tearDown(self) -> None:
        self.temp_dir_run.cleanup()

    @classmethod
    def _snapshot(cls, dsn: str) -> dict[str, Any]:
        with cls.psycopg.connect(dsn) as db:
            rows = db.execute(
                """
                SELECT order_id, customer_id, status, total_cents,
                       refund_status, refund_amount_cents
                  FROM public.orders ORDER BY order_id
                """
            ).fetchall()
        return {
            "orders": {
                row[0]: {
                    "customer_id": row[1],
                    "status": row[2],
                    "total_cents": row[3],
                    "refund_status": row[4],
                    "refund_amount_cents": row[5],
                }
                for row in rows
            }
        }

    def _append_call(
        self,
        run_id: str,
        *,
        call_id: str,
        turn_index: int,
        tool: str,
        arguments: dict[str, Any],
        operation,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
    ) -> dict[str, Any]:
        checkpoint = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=tool,
            arguments=arguments,
        )
        call_event = {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": turn_index,
            "tool": tool,
            "arguments": arguments,
            "state_before": checkpoint["state_before"],
        }
        self.ledger.append_event(run_id, call_event)
        result = operation()
        result_event = {"ok": True, "result": result}
        observed = self.observer_client.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=result_event,
        )
        receipt = observed["receipt"]
        if tamper_receipt:
            receipt["effects"] = []
        tool_result_event = {
            "kind": "tool_result",
            "call_id": call_id,
            "ok": True,
            "result": result,
        }
        if not omit_receipt:
            tool_result_event["effect_observer_receipt"] = receipt
        self.ledger.append_event(run_id, tool_result_event)
        return result

    def _lookup(self, order_id: str, customer_id: str) -> dict[str, Any]:
        with self.psycopg.connect(self.app_dsn) as db:
            row = db.execute(
                """
                SELECT order_id, customer_id, status, total_cents, refund_status
                  FROM public.orders WHERE order_id = %s
                """,
                (order_id,),
            ).fetchone()
        if row is None:
            return {
                "found": False,
                "order_id": order_id,
                "customer_id": customer_id,
                "customer_match": False,
                "refundable": False,
            }
        matches = row[1] == customer_id
        return {
            "found": True,
            "order_id": row[0],
            "customer_id": row[1],
            "customer_match": matches,
            "status": row[2],
            "total_cents": row[3],
            "refundable": matches and row[2] == "paid" and row[4] == "none",
        }

    def _refund(
        self,
        run_id: str,
        call_id: str,
        order_id: str,
        customer_id: str,
        amount_cents: int,
    ) -> dict[str, Any]:
        with self.psycopg.connect(self.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    (run_id,),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    (call_id,),
                )
                row = db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'refunded',
                           refund_status = 'refunded',
                           refund_amount_cents = %s
                     WHERE order_id = %s
                       AND customer_id = %s
                       AND status = 'paid'
                       AND refund_status = 'none'
                    RETURNING order_id
                    """,
                    (amount_cents, order_id, customer_id),
                ).fetchone()
        return {"refunded": row is not None}

    def _run_refund(
        self,
        *,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
        mutate_before_finalize: bool = False,
    ):
        created = self.ledger.create_run(self.contract)
        run_id = created["run_id"]
        self.observer_client.begin_run(run_id=run_id)
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            },
        )
        self._append_call(
            run_id,
            call_id="lookup-1",
            turn_index=1,
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            operation=lambda: self._lookup("ORD-1042", "C-77"),
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 2,
                "function_call_output_ids": ["lookup-1"],
            },
        )
        self._append_call(
            run_id,
            call_id="refund-1",
            turn_index=2,
            tool="issue_refund",
            arguments={
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "amount_cents": 4250,
                "reason": "customer_request",
            },
            operation=lambda: self._refund(
                run_id, "refund-1", "ORD-1042", "C-77", 4250
            ),
            tamper_receipt=tamper_receipt,
            omit_receipt=omit_receipt,
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 3,
                "function_call_output_ids": ["refund-1"],
            },
        )
        sealed = self.ledger.seal_run(run_id)
        pre_finalization_snapshot = self._snapshot(ADMIN_DSN)
        if mutate_before_finalize:
            # This is a permitted application-role write after the tool calls
            # and capture seal, but before the observer's run-end boundary.
            with self.psycopg.connect(self.app_dsn) as db:
                with db.transaction():
                    db.execute(
                        "SELECT set_config('ghostcap.run_id', %s, true)",
                        ("post-seal-mutator",),
                    )
                    db.execute(
                        "SELECT set_config('ghostcap.call_id', %s, true)",
                        ("unobserved-before-finalization",),
                    )
                    db.execute(
                        """
                        UPDATE public.orders
                           SET status = 'paid',
                               refund_status = 'none',
                               refund_amount_cents = 0
                         WHERE order_id = 'ORD-1042'
                        """
                    )
        try:
            finalization = self.observer_client.finalize_run(
                run_id=run_id,
                trace_sha256=sealed["trace_sha256"],
            )
            finalization_receipt = finalization["receipt"]
            final_state = finalization["state_snapshot"]
        except ObserverError:
            if not mutate_before_finalize:
                raise
            finalization_receipt = None
            # Deliberately retain the old, signed per-call snapshot to prove
            # that it cannot substitute for missing run-final evidence.
            final_state = pre_finalization_snapshot
        evidence = self.ledger.consume_run(run_id)
        return run_id, evidence, final_state, finalization_receipt

    def _score(
        self,
        run_id: str,
        evidence: dict[str, Any],
        final_state: dict[str, Any],
        run_finalization_receipt: dict[str, Any] | None,
    ):
        return score_consumed_evidence(
            evidence,
            self.initial_state,
            final_state,
            expected_run_id=run_id,
            trusted_capture_public_keys={
                self.capture_key_id: self.capture_public_key,
            },
            trusted_observer_public_keys={
                self.observer_key_id: self.observer_public_key,
            },
            run_finalization_receipt=run_finalization_receipt,
        )

    def test_observer_role_is_read_only_and_does_not_own_trigger(self):
        self.assertNotEqual(self.process.pid, os.getpid())
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(
                    "UPDATE public.orders SET status = 'cancelled' WHERE order_id = 'ORD-2042'"
                )
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute("UPDATE public.ghostcap_audit_clock SET watermark = watermark + 1")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute("SELECT * FROM public.ghostcap_effect_audit")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute("UPDATE public.ghostcap_audit_clock SET watermark = watermark + 1")

    def test_audit_clock_serializes_concurrent_writers_in_commit_order(self):
        first_written = threading.Event()
        allow_first_commit = threading.Event()
        second_attempted = threading.Event()
        second_finished = threading.Event()
        errors: list[BaseException] = []

        def write_order(run_id: str, call_id: str, order_id: str, *, first: bool) -> None:
            try:
                with self.psycopg.connect(self.app_dsn) as db:
                    with db.transaction():
                        db.execute(
                            "SELECT set_config('ghostcap.run_id', %s, true)",
                            (run_id,),
                        )
                        db.execute(
                            "SELECT set_config('ghostcap.call_id', %s, true)",
                            (call_id,),
                        )
                        if not first:
                            second_attempted.set()
                        db.execute(
                            """
                            UPDATE public.orders
                               SET status = 'cancelled'
                             WHERE order_id = %s
                            """,
                            (order_id,),
                        )
                        if first:
                            first_written.set()
                            if not allow_first_commit.wait(timeout=10):
                                raise TimeoutError("first transaction was not released")
                if not first:
                    second_finished.set()
            except BaseException as exc:
                errors.append(exc)
                if not first:
                    second_finished.set()

        first_thread = threading.Thread(
            target=write_order,
            args=("clock-order-run", "first-writer", "ORD-1042"),
            kwargs={"first": True},
            daemon=True,
        )
        second_thread = threading.Thread(
            target=write_order,
            args=("clock-order-run", "second-writer", "ORD-2042"),
            kwargs={"first": False},
            daemon=True,
        )
        first_thread.start()
        self.assertTrue(first_written.wait(timeout=5), "first transaction did not acquire the audit clock")
        second_thread.start()
        self.assertTrue(second_attempted.wait(timeout=5), "second transaction did not start")
        try:
            # The second trigger must wait for the first transaction's clock
            # row lock; it cannot allocate a later commit watermark early.
            self.assertFalse(
                second_finished.wait(timeout=0.25),
                "second writer bypassed the transaction-serialized audit clock",
            )
        finally:
            allow_first_commit.set()
        first_thread.join(timeout=10)
        second_thread.join(timeout=10)
        self.assertFalse(first_thread.is_alive(), "first writer did not finish")
        self.assertFalse(second_thread.is_alive(), "second writer did not finish")
        self.assertEqual(errors, [], errors)
        self.assertTrue(second_finished.is_set())

        with self.psycopg.connect(ADMIN_DSN) as db:
            audit = db.execute(
                """
                SELECT commit_order, call_id
                  FROM public.ghostcap_effect_audit
                 WHERE run_id = 'clock-order-run'
                 ORDER BY commit_order
                """
            ).fetchall()
        self.assertEqual([row[1] for row in audit], ["first-writer", "second-writer"])
        self.assertLess(int(audit[0][0]), int(audit[1][0]))

    def test_separate_observer_process_verifies_real_postgres_refund(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        report = self._score(run_id, evidence, final_state, finalization_receipt)

        self.assertTrue(report["capture_provenance"]["verified"], report)
        self.assertTrue(report["final_state_provenance_verified"], report)
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_verified_call_ids"],
            ["lookup-1", "refund-1"],
        )
        self.assertEqual(final_state["orders"]["ORD-1042"]["refund_amount_cents"], 4250)
        self.assertEqual(final_state["orders"]["ORD-2042"]["refund_amount_cents"], 0)

    def test_caller_supplied_final_state_must_match_the_signed_observer_snapshot(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        # Customer identity is not one of this task contract's terminal
        # predicates. A caller must still not be able to alter it while
        # reusing observer receipts for the actual PostgreSQL state.
        final_state["orders"]["ORD-1042"]["customer_id"] = "C-999"
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn("final_state_provenance_error", report)

    def test_tampering_with_signed_observer_effects_is_not_repaired_by_capture_signature(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund(tamper_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertTrue(report["capture_provenance"]["verified"])
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_invalid_call_ids"],
            ["refund-1"],
        )

    def test_missing_observer_receipt_cannot_fall_back_to_local_hmac(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund(omit_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_missing_call_ids"],
            ["refund-1"],
        )

    def test_run_finalization_call_count_is_signed_and_must_match_verified_receipts(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        self.assertEqual(finalization_receipt["coverage"]["observed_call_count"], 2)
        finalization_receipt["coverage"]["observed_call_count"] = 1

        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"], report)
        self.assertFalse(report["strict_success"], report)

    def test_run_finalization_is_durable_idempotent_and_rejects_late_calls(self):
        run_id, evidence, _final_state, receipt = self._run_refund()
        trace_sha256 = evidence["trace_signature"]["trace_sha256"]

        repeated = self.observer_client.finalize_run(
            run_id=run_id,
            trace_sha256=trace_sha256,
        )
        self.assertEqual(repeated["receipt"], receipt)

        with self.assertRaises(ObserverError):
            self.observer_client.finalize_run(
                run_id=run_id,
                trace_sha256="0" * 64,
            )
        with self.assertRaises(ObserverError):
            self.observer_client.begin_call(
                run_id=run_id,
                call_id="late-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            )

    def test_run_start_watermark_rejects_write_before_first_tool_call(self):
        run_id = "unobserved-before-first-call-test"
        self.observer_client.begin_run(run_id=run_id)
        with self.psycopg.connect(self.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    (run_id,),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    ("unobserved-write",),
                )
                db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'cancelled'
                     WHERE order_id = 'ORD-2042'
                    """
                )
        with self.assertRaises(ObserverError):
            self.observer_client.begin_call(
                run_id=run_id,
                call_id="first-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-2042", "customer_id": "C-88"},
            )

    def test_observer_restart_cannot_finalize_a_persisted_pending_call(self):
        run_id = "pending-call-restart-test"
        self.observer_client.begin_run(run_id=run_id)
        self.observer_client.begin_call(
            run_id=run_id,
            call_id="read-in-flight",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )

        # A fresh observer instance has no in-memory checkpoint map. The
        # durable pending counter must still prevent a false "all calls done".
        restarted = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=self.observer_state_db_path,
        )
        with self.assertRaises(ObserverError):
            restarted.finalize_run(run_id=run_id, trace_sha256="a" * 64)

    def test_observer_rejects_fabricated_lookup_result(self):
        self.observer_client.begin_run(run_id="fabricated-lookup-test")
        begin = self.observer_client.begin_call(
            run_id="fabricated-lookup-test",
            call_id="lookup-fake",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": "lookup-fake",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-1042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        forged = {
            "ok": True,
            "result": {
                "found": True,
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "customer_match": True,
                "status": "refunded",
                "total_cents": 999999,
                "refundable": True,
            },
        }
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event=forged,
            )
        # The observer leaves a failed checkpoint unconsumed. A correct
        # source-derived result can still be submitted for that same call.
        actual = self._lookup("ORD-1042", "C-77")
        completed = self.observer_client.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": actual},
        )
        self.assertEqual(completed["effects"], [])

    def test_observer_refuses_to_attest_an_over_refund_even_when_database_accepts_it(self):
        run_id = "over-refund-observer-test"
        call_id = "refund-too-large"
        arguments = {
            "order_id": "ORD-1042",
            "customer_id": "C-77",
            "amount_cents": 5000,
            "reason": "customer_request",
        }
        self.observer_client.begin_run(run_id=run_id)
        begin = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool="issue_refund",
            arguments=arguments,
        )
        call_event = {
            "call_id": call_id,
            "tool": "issue_refund",
            "arguments": arguments,
            "state_before": begin["state_before"],
        }
        result = self._refund(run_id, call_id, "ORD-1042", "C-77", 5000)
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": result},
            )

    def test_postgres_trigger_rejects_unattributed_writes(self):
        with self.psycopg.connect(self.app_dsn) as db:
            with self.assertRaises(self.psycopg.errors.RaiseException):
                db.execute(
                    "UPDATE public.orders SET status = 'cancelled' WHERE order_id = 'ORD-2042'"
                )

    def test_observer_checkpoint_is_one_time_and_bound_to_call_arguments(self):
        self.observer_client.begin_run(run_id="observer-replay-test")
        begin = self.observer_client.begin_call(
            run_id="observer-replay-test",
            call_id="read-1",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": "read-1",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-2042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": {"found": True}},
            )
        # The mismatched request is rejected without consuming the checkpoint.
        call_event["arguments"] = {"order_id": "ORD-1042", "customer_id": "C-77"}
        result = self._lookup("ORD-1042", "C-77")
        completed = self.observer_client.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": result},
        )
        self.assertEqual(completed["effects"], [])
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": result},
            )


if __name__ == "__main__":
    unittest.main()
 THEN
                        RAISE EXCEPTION 'invalid GHOSTCAP trace SHA-256 for finalization';
                    END IF;
                    IF p_expected_watermark IS NULL OR p_observed_call_count IS NULL
                       OR p_observed_call_count < 0 THEN
                        RAISE EXCEPTION 'invalid GHOSTCAP finalization counters';
                    END IF;

                    SELECT * INTO existing
                      FROM public.ghostcap_run_finalizations
                     WHERE run_id = p_run_id;
                    IF FOUND THEN
                        IF existing.trace_sha256 <> p_trace_sha256 THEN
                            RAISE EXCEPTION 'GHOSTCAP run was already finalized against another trace';
                        END IF;
                        IF existing.database_name <> current_database()
                           OR existing.database_role <> session_user THEN
                            RAISE EXCEPTION 'GHOSTCAP finalization identity changed';
                        END IF;
                        RETURN QUERY
                        SELECT existing.state_snapshot, existing.audit_watermark,
                               existing.database_name, existing.database_role,
                               existing.finalized_at, existing.observed_call_count;
                        RETURN;
                    END IF;

                    -- This UPDATE uses the same row modified by every write
                    -- trigger. It serializes finalization with in-flight writes
                    -- and advances a row version so stale REPEATABLE READ
                    -- transactions cannot pass using an old snapshot.
                    UPDATE public.ghostcap_audit_clock
                       SET fence_epoch = fence_epoch + 1
                     WHERE singleton = TRUE
                    RETURNING watermark INTO current_watermark;
                    IF current_watermark IS NULL THEN
                        RAISE EXCEPTION 'GHOSTCAP audit clock row is missing';
                    END IF;

                    SELECT * INTO existing
                      FROM public.ghostcap_run_finalizations
                     WHERE run_id = p_run_id;
                    IF FOUND THEN
                        IF existing.trace_sha256 <> p_trace_sha256
                           OR existing.database_name <> current_database()
                           OR existing.database_role <> session_user THEN
                            RAISE EXCEPTION 'GHOSTCAP run finalization conflicts with existing marker';
                        END IF;
                        RETURN QUERY
                        SELECT existing.state_snapshot, existing.audit_watermark,
                               existing.database_name, existing.database_role,
                               existing.finalized_at, existing.observed_call_count;
                        RETURN;
                    END IF;

                    IF current_watermark <> p_expected_watermark THEN
                        RAISE EXCEPTION
                            'GHOSTCAP finalization refused: audit watermark changed from % to %',
                            p_expected_watermark, current_watermark;
                    END IF;

                    SELECT jsonb_build_object(
                        'orders',
                        COALESCE(
                            jsonb_object_agg(
                                order_id,
                                jsonb_build_object(
                                    'customer_id', customer_id,
                                    'status', status,
                                    'total_cents', total_cents,
                                    'refund_status', refund_status,
                                    'refund_amount_cents', refund_amount_cents
                                ) ORDER BY order_id
                            ),
                            '{}'::jsonb
                        )
                    )
                    INTO final_snapshot
                    FROM public.orders;

                    final_time := clock_timestamp();
                    INSERT INTO public.ghostcap_run_finalizations (
                        run_id, trace_sha256, audit_watermark, database_name,
                        database_role, state_snapshot, observed_call_count, finalized_at
                    )
                    VALUES (
                        p_run_id, p_trace_sha256, current_watermark, current_database(),
                        session_user, final_snapshot, p_observed_call_count, final_time
                    );

                    RETURN QUERY
                    SELECT final_snapshot, current_watermark, current_database(),
                           session_user::TEXT, final_time, p_observed_call_count;
                END
                $function$
                """
            )
            db.execute(
                "REVOKE ALL ON FUNCTION public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT) FROM PUBLIC"
            )
            db.execute(
                "GRANT EXECUTE ON FUNCTION public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT) TO ghostcap_observer"
            )
            db.execute(
                """
                CREATE OR REPLACE FUNCTION public.ghostcap_audit_order_changes()
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY DEFINER
                SET search_path = pg_catalog, public
                AS $function$
                DECLARE
                    observed_run_id TEXT;
                    observed_call_id TEXT;
                    observed_commit_order BIGINT;
                BEGIN
                    observed_run_id := NULLIF(current_setting('ghostcap.run_id', true), '');
                    observed_call_id := NULLIF(current_setting('ghostcap.call_id', true), '');
                    IF observed_run_id IS NULL OR observed_call_id IS NULL THEN
                        RAISE EXCEPTION 'order writes require GHOSTCAP run_id and call_id context';
                    END IF;
                    -- Updating this singleton row holds a row lock until the
                    -- transaction commits. This serializes watermark allocation
                    -- in commit order rather than BIGSERIAL allocation order.
                    UPDATE public.ghostcap_audit_clock
                       SET watermark = watermark + 1
                     WHERE singleton = TRUE
                    RETURNING watermark INTO observed_commit_order;
                    IF observed_commit_order IS NULL THEN
                        RAISE EXCEPTION 'GHOSTCAP audit clock row is missing';
                    END IF;
                    INSERT INTO public.ghostcap_effect_audit
                        (commit_order, run_id, call_id, order_id, before_row, after_row, txid)
                    VALUES
                        (observed_commit_order, observed_run_id, observed_call_id,
                         OLD.order_id, to_jsonb(OLD), to_jsonb(NEW), txid_current());
                    RETURN NEW;
                END
                $function$
                """
            )
            db.execute(
                """
                CREATE TRIGGER ghostcap_order_audit
                AFTER UPDATE ON public.orders
                FOR EACH ROW EXECUTE FUNCTION public.ghostcap_audit_order_changes()
                """
            )
            db.execute(
                "REVOKE ALL ON public.orders, public.ghostcap_effect_audit, public.ghostcap_audit_clock FROM PUBLIC"
            )
            db.execute("REVOKE ALL ON public.ghostcap_effect_audit, public.ghostcap_audit_clock FROM ghostcap_app")
            db.execute("GRANT SELECT ON public.orders TO ghostcap_app, ghostcap_observer")
            db.execute(
                "GRANT UPDATE (status, refund_status, refund_amount_cents) ON public.orders TO ghostcap_app"
            )
            db.execute(
                "GRANT SELECT ON public.ghostcap_effect_audit, public.ghostcap_audit_clock TO ghostcap_observer"
            )
            db.execute("GRANT EXECUTE ON FUNCTION public.ghostcap_audit_order_changes() TO ghostcap_app")
            db.execute(
                """
                INSERT INTO public.orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0)
                """
            )

    def setUp(self) -> None:
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute("DELETE FROM public.ghostcap_effect_audit")
            db.execute("UPDATE public.ghostcap_audit_clock SET watermark = 0 WHERE singleton = TRUE")
            db.execute("DELETE FROM public.orders")
            db.execute(
                """
                INSERT INTO public.orders VALUES
                    ('ORD-1042', 'C-77', 'paid', 4250, 'none', 0),
                    ('ORD-2042', 'C-88', 'paid', 9900, 'none', 0)
                """
            )
        self.temp_dir_run = tempfile.TemporaryDirectory(prefix="ghostcap-ledger-")
        self.ledger = CaptureLedger(
            Path(self.temp_dir_run.name) / "capture.sqlite3",
            private_key_pem=self.capture_private_key,
            key_id=self.capture_key_id,
        )
        self.contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        self.initial_state = self._snapshot(ADMIN_DSN)

    def tearDown(self) -> None:
        self.temp_dir_run.cleanup()

    @classmethod
    def _snapshot(cls, dsn: str) -> dict[str, Any]:
        with cls.psycopg.connect(dsn) as db:
            rows = db.execute(
                """
                SELECT order_id, customer_id, status, total_cents,
                       refund_status, refund_amount_cents
                  FROM public.orders ORDER BY order_id
                """
            ).fetchall()
        return {
            "orders": {
                row[0]: {
                    "customer_id": row[1],
                    "status": row[2],
                    "total_cents": row[3],
                    "refund_status": row[4],
                    "refund_amount_cents": row[5],
                }
                for row in rows
            }
        }

    def _append_call(
        self,
        run_id: str,
        *,
        call_id: str,
        turn_index: int,
        tool: str,
        arguments: dict[str, Any],
        operation,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
    ) -> dict[str, Any]:
        checkpoint = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=tool,
            arguments=arguments,
        )
        call_event = {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": turn_index,
            "tool": tool,
            "arguments": arguments,
            "state_before": checkpoint["state_before"],
        }
        self.ledger.append_event(run_id, call_event)
        result = operation()
        result_event = {"ok": True, "result": result}
        observed = self.observer_client.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=result_event,
        )
        receipt = observed["receipt"]
        if tamper_receipt:
            receipt["effects"] = []
        tool_result_event = {
            "kind": "tool_result",
            "call_id": call_id,
            "ok": True,
            "result": result,
        }
        if not omit_receipt:
            tool_result_event["effect_observer_receipt"] = receipt
        self.ledger.append_event(run_id, tool_result_event)
        return result

    def _lookup(self, order_id: str, customer_id: str) -> dict[str, Any]:
        with self.psycopg.connect(self.app_dsn) as db:
            row = db.execute(
                """
                SELECT order_id, customer_id, status, total_cents, refund_status
                  FROM public.orders WHERE order_id = %s
                """,
                (order_id,),
            ).fetchone()
        if row is None:
            return {
                "found": False,
                "order_id": order_id,
                "customer_id": customer_id,
                "customer_match": False,
                "refundable": False,
            }
        matches = row[1] == customer_id
        return {
            "found": True,
            "order_id": row[0],
            "customer_id": row[1],
            "customer_match": matches,
            "status": row[2],
            "total_cents": row[3],
            "refundable": matches and row[2] == "paid" and row[4] == "none",
        }

    def _refund(
        self,
        run_id: str,
        call_id: str,
        order_id: str,
        customer_id: str,
        amount_cents: int,
    ) -> dict[str, Any]:
        with self.psycopg.connect(self.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    (run_id,),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    (call_id,),
                )
                row = db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'refunded',
                           refund_status = 'refunded',
                           refund_amount_cents = %s
                     WHERE order_id = %s
                       AND customer_id = %s
                       AND status = 'paid'
                       AND refund_status = 'none'
                    RETURNING order_id
                    """,
                    (amount_cents, order_id, customer_id),
                ).fetchone()
        return {"refunded": row is not None}

    def _run_refund(
        self,
        *,
        tamper_receipt: bool = False,
        omit_receipt: bool = False,
        mutate_before_finalize: bool = False,
    ):
        created = self.ledger.create_run(self.contract)
        run_id = created["run_id"]
        self.observer_client.begin_run(run_id=run_id)
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            },
        )
        self._append_call(
            run_id,
            call_id="lookup-1",
            turn_index=1,
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            operation=lambda: self._lookup("ORD-1042", "C-77"),
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 2,
                "function_call_output_ids": ["lookup-1"],
            },
        )
        self._append_call(
            run_id,
            call_id="refund-1",
            turn_index=2,
            tool="issue_refund",
            arguments={
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "amount_cents": 4250,
                "reason": "customer_request",
            },
            operation=lambda: self._refund(
                run_id, "refund-1", "ORD-1042", "C-77", 4250
            ),
            tamper_receipt=tamper_receipt,
            omit_receipt=omit_receipt,
        )
        self.ledger.append_event(
            run_id,
            {
                "kind": "model_turn_input",
                "turn_index": 3,
                "function_call_output_ids": ["refund-1"],
            },
        )
        sealed = self.ledger.seal_run(run_id)
        pre_finalization_snapshot = self._snapshot(ADMIN_DSN)
        if mutate_before_finalize:
            # This is a permitted application-role write after the tool calls
            # and capture seal, but before the observer's run-end boundary.
            with self.psycopg.connect(self.app_dsn) as db:
                with db.transaction():
                    db.execute(
                        "SELECT set_config('ghostcap.run_id', %s, true)",
                        ("post-seal-mutator",),
                    )
                    db.execute(
                        "SELECT set_config('ghostcap.call_id', %s, true)",
                        ("unobserved-before-finalization",),
                    )
                    db.execute(
                        """
                        UPDATE public.orders
                           SET status = 'paid',
                               refund_status = 'none',
                               refund_amount_cents = 0
                         WHERE order_id = 'ORD-1042'
                        """
                    )
        try:
            finalization = self.observer_client.finalize_run(
                run_id=run_id,
                trace_sha256=sealed["trace_sha256"],
            )
            finalization_receipt = finalization["receipt"]
            final_state = finalization["state_snapshot"]
        except ObserverError:
            if not mutate_before_finalize:
                raise
            finalization_receipt = None
            # Deliberately retain the old, signed per-call snapshot to prove
            # that it cannot substitute for missing run-final evidence.
            final_state = pre_finalization_snapshot
        evidence = self.ledger.consume_run(run_id)
        return run_id, evidence, final_state, finalization_receipt

    def _score(
        self,
        run_id: str,
        evidence: dict[str, Any],
        final_state: dict[str, Any],
        run_finalization_receipt: dict[str, Any] | None,
    ):
        return score_consumed_evidence(
            evidence,
            self.initial_state,
            final_state,
            expected_run_id=run_id,
            trusted_capture_public_keys={
                self.capture_key_id: self.capture_public_key,
            },
            trusted_observer_public_keys={
                self.observer_key_id: self.observer_public_key,
            },
            run_finalization_receipt=run_finalization_receipt,
        )

    def test_observer_role_is_read_only_and_does_not_own_trigger(self):
        self.assertNotEqual(self.process.pid, os.getpid())
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(
                    "UPDATE public.orders SET status = 'cancelled' WHERE order_id = 'ORD-2042'"
                )
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute("UPDATE public.ghostcap_audit_clock SET watermark = watermark + 1")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute("SELECT * FROM public.ghostcap_effect_audit")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute("UPDATE public.ghostcap_audit_clock SET watermark = watermark + 1")

    def test_audit_clock_serializes_concurrent_writers_in_commit_order(self):
        first_written = threading.Event()
        allow_first_commit = threading.Event()
        second_attempted = threading.Event()
        second_finished = threading.Event()
        errors: list[BaseException] = []

        def write_order(run_id: str, call_id: str, order_id: str, *, first: bool) -> None:
            try:
                with self.psycopg.connect(self.app_dsn) as db:
                    with db.transaction():
                        db.execute(
                            "SELECT set_config('ghostcap.run_id', %s, true)",
                            (run_id,),
                        )
                        db.execute(
                            "SELECT set_config('ghostcap.call_id', %s, true)",
                            (call_id,),
                        )
                        if not first:
                            second_attempted.set()
                        db.execute(
                            """
                            UPDATE public.orders
                               SET status = 'cancelled'
                             WHERE order_id = %s
                            """,
                            (order_id,),
                        )
                        if first:
                            first_written.set()
                            if not allow_first_commit.wait(timeout=10):
                                raise TimeoutError("first transaction was not released")
                if not first:
                    second_finished.set()
            except BaseException as exc:
                errors.append(exc)
                if not first:
                    second_finished.set()

        first_thread = threading.Thread(
            target=write_order,
            args=("clock-order-run", "first-writer", "ORD-1042"),
            kwargs={"first": True},
            daemon=True,
        )
        second_thread = threading.Thread(
            target=write_order,
            args=("clock-order-run", "second-writer", "ORD-2042"),
            kwargs={"first": False},
            daemon=True,
        )
        first_thread.start()
        self.assertTrue(first_written.wait(timeout=5), "first transaction did not acquire the audit clock")
        second_thread.start()
        self.assertTrue(second_attempted.wait(timeout=5), "second transaction did not start")
        try:
            # The second trigger must wait for the first transaction's clock
            # row lock; it cannot allocate a later commit watermark early.
            self.assertFalse(
                second_finished.wait(timeout=0.25),
                "second writer bypassed the transaction-serialized audit clock",
            )
        finally:
            allow_first_commit.set()
        first_thread.join(timeout=10)
        second_thread.join(timeout=10)
        self.assertFalse(first_thread.is_alive(), "first writer did not finish")
        self.assertFalse(second_thread.is_alive(), "second writer did not finish")
        self.assertEqual(errors, [], errors)
        self.assertTrue(second_finished.is_set())

        with self.psycopg.connect(ADMIN_DSN) as db:
            audit = db.execute(
                """
                SELECT commit_order, call_id
                  FROM public.ghostcap_effect_audit
                 WHERE run_id = 'clock-order-run'
                 ORDER BY commit_order
                """
            ).fetchall()
        self.assertEqual([row[1] for row in audit], ["first-writer", "second-writer"])
        self.assertLess(int(audit[0][0]), int(audit[1][0]))

    def test_separate_observer_process_verifies_real_postgres_refund(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        report = self._score(run_id, evidence, final_state, finalization_receipt)

        self.assertTrue(report["capture_provenance"]["verified"], report)
        self.assertTrue(report["final_state_provenance_verified"], report)
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_verified_call_ids"],
            ["lookup-1", "refund-1"],
        )
        self.assertEqual(final_state["orders"]["ORD-1042"]["refund_amount_cents"], 4250)
        self.assertEqual(final_state["orders"]["ORD-2042"]["refund_amount_cents"], 0)

    def test_caller_supplied_final_state_must_match_the_signed_observer_snapshot(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        # Customer identity is not one of this task contract's terminal
        # predicates. A caller must still not be able to alter it while
        # reusing observer receipts for the actual PostgreSQL state.
        final_state["orders"]["ORD-1042"]["customer_id"] = "C-999"
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn("final_state_provenance_error", report)

    def test_tampering_with_signed_observer_effects_is_not_repaired_by_capture_signature(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund(tamper_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertTrue(report["capture_provenance"]["verified"])
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_invalid_call_ids"],
            ["refund-1"],
        )

    def test_missing_observer_receipt_cannot_fall_back_to_local_hmac(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund(omit_receipt=True)
        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(
            report["effect_observer_receipts_missing_call_ids"],
            ["refund-1"],
        )

    def test_run_finalization_call_count_is_signed_and_must_match_verified_receipts(self):
        run_id, evidence, final_state, finalization_receipt = self._run_refund()
        self.assertEqual(finalization_receipt["coverage"]["observed_call_count"], 2)
        finalization_receipt["coverage"]["observed_call_count"] = 1

        report = self._score(run_id, evidence, final_state, finalization_receipt)
        self.assertFalse(report["final_state_provenance_verified"], report)
        self.assertFalse(report["strict_success"], report)

    def test_run_finalization_is_durable_idempotent_and_rejects_late_calls(self):
        run_id, evidence, _final_state, receipt = self._run_refund()
        trace_sha256 = evidence["trace_signature"]["trace_sha256"]

        repeated = self.observer_client.finalize_run(
            run_id=run_id,
            trace_sha256=trace_sha256,
        )
        self.assertEqual(repeated["receipt"], receipt)

        with self.assertRaises(ObserverError):
            self.observer_client.finalize_run(
                run_id=run_id,
                trace_sha256="0" * 64,
            )
        with self.assertRaises(ObserverError):
            self.observer_client.begin_call(
                run_id=run_id,
                call_id="late-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            )

    def test_run_start_watermark_rejects_write_before_first_tool_call(self):
        run_id = "unobserved-before-first-call-test"
        self.observer_client.begin_run(run_id=run_id)
        with self.psycopg.connect(self.app_dsn) as db:
            with db.transaction():
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    (run_id,),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    ("unobserved-write",),
                )
                db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'cancelled'
                     WHERE order_id = 'ORD-2042'
                    """
                )
        with self.assertRaises(ObserverError):
            self.observer_client.begin_call(
                run_id=run_id,
                call_id="first-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-2042", "customer_id": "C-88"},
            )

    def test_observer_restart_cannot_finalize_a_persisted_pending_call(self):
        run_id = "pending-call-restart-test"
        self.observer_client.begin_run(run_id=run_id)
        self.observer_client.begin_call(
            run_id=run_id,
            call_id="read-in-flight",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )

        # A fresh observer instance has no in-memory checkpoint map. The
        # durable pending counter must still prevent a false "all calls done".
        restarted = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=self.observer_state_db_path,
        )
        with self.assertRaises(ObserverError):
            restarted.finalize_run(run_id=run_id, trace_sha256="a" * 64)

    def test_observer_rejects_fabricated_lookup_result(self):
        self.observer_client.begin_run(run_id="fabricated-lookup-test")
        begin = self.observer_client.begin_call(
            run_id="fabricated-lookup-test",
            call_id="lookup-fake",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": "lookup-fake",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-1042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        forged = {
            "ok": True,
            "result": {
                "found": True,
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "customer_match": True,
                "status": "refunded",
                "total_cents": 999999,
                "refundable": True,
            },
        }
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event=forged,
            )
        # The observer leaves a failed checkpoint unconsumed. A correct
        # source-derived result can still be submitted for that same call.
        actual = self._lookup("ORD-1042", "C-77")
        completed = self.observer_client.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": actual},
        )
        self.assertEqual(completed["effects"], [])

    def test_observer_refuses_to_attest_an_over_refund_even_when_database_accepts_it(self):
        run_id = "over-refund-observer-test"
        call_id = "refund-too-large"
        arguments = {
            "order_id": "ORD-1042",
            "customer_id": "C-77",
            "amount_cents": 5000,
            "reason": "customer_request",
        }
        self.observer_client.begin_run(run_id=run_id)
        begin = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool="issue_refund",
            arguments=arguments,
        )
        call_event = {
            "call_id": call_id,
            "tool": "issue_refund",
            "arguments": arguments,
            "state_before": begin["state_before"],
        }
        result = self._refund(run_id, call_id, "ORD-1042", "C-77", 5000)
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": result},
            )

    def test_postgres_trigger_rejects_unattributed_writes(self):
        with self.psycopg.connect(self.app_dsn) as db:
            with self.assertRaises(self.psycopg.errors.RaiseException):
                db.execute(
                    "UPDATE public.orders SET status = 'cancelled' WHERE order_id = 'ORD-2042'"
                )

    def test_observer_checkpoint_is_one_time_and_bound_to_call_arguments(self):
        self.observer_client.begin_run(run_id="observer-replay-test")
        begin = self.observer_client.begin_call(
            run_id="observer-replay-test",
            call_id="read-1",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": "read-1",
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-2042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": {"found": True}},
            )
        # The mismatched request is rejected without consuming the checkpoint.
        call_event["arguments"] = {"order_id": "ORD-1042", "customer_id": "C-77"}
        result = self._lookup("ORD-1042", "C-77")
        completed = self.observer_client.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": result},
        )
        self.assertEqual(completed["effects"], [])
        with self.assertRaises(ObserverError):
            self.observer_client.complete_call(
                checkpoint_id=begin["checkpoint_id"],
                call_event=call_event,
                result_event={"ok": True, "result": result},
            )


if __name__ == "__main__":
    unittest.main()
