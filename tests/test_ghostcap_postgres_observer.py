"""Separate-process PostgreSQL sandbox tests for the GHOSTCAP effect observer.

CI supplies GHOSTCAP_TEST_POSTGRES_DSN from an ephemeral PostgreSQL service
container. The observer is launched as a separate OS process with a SELECT-only
database role and its own Ed25519 private-key file.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ghostcap_v06.capture_service import CaptureConflict, CaptureLedger, score_consumed_evidence
from ghostcap_v06.postgres_observer import ObserverError, PostgresEffectObserver, PostgresObserverClient
from ghostcap_v06.signing_service import RemoteEd25519SignerClient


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
    def _free_loopback_port(cls) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            return int(listener.getsockname()[1])

    @classmethod
    def _start_local_signer(cls) -> None:
        if cls.remote_signer_mode:
            raise RuntimeError("cannot restart an externally managed signing service from this test")
        cls.signer_log_path = Path(cls.temp_dir.name) / "signing-service.log"
        signer_command = [
            sys.executable,
            "-m",
            "ghostcap_v06.signing_service",
            "--host", "127.0.0.1",
            "--port", str(cls.signer_port),
        ]
        if cls.signer_isolated_uid:
            env_binary = shutil.which("env") or "/usr/bin/env"
            signer_command = [
                "sudo", "-n", "-u", "nobody", "--", env_binary,
                "PATH=" + os.environ.get("PATH", ""),
                "PYTHONPATH=" + str(cls.signer_code_root),
                "GHOSTCAP_SIGNING_PRIVATE_KEY_FILE=" + str(cls.observer_key_path),
                "GHOSTCAP_SIGNING_KEY_ID=" + cls.observer_key_id,
                "GHOSTCAP_SIGNING_OBSERVER_ID=" + cls.observer_id,
                "GHOSTCAP_SIGNING_BEARER_TOKEN=" + cls.signer_token,
                *signer_command,
            ]
        with cls.signer_log_path.open("w", encoding="utf-8") as signer_log:
            cls.signer_process = subprocess.Popen(
                signer_command,
                cwd=str(cls.signer_code_root if cls.signer_isolated_uid else ROOT),
                env=None if cls.signer_isolated_uid else cls.signer_env,
                stdout=signer_log,
                stderr=subprocess.STDOUT,
            )
        client = RemoteEd25519SignerClient(
            cls.signer_url,
            cls.signer_token,
            key_id=cls.observer_key_id,
            observer_id=cls.observer_id,
            timeout=1,
        )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if cls.signer_process.poll() is not None:
                diagnostic = cls.signer_log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError("signing service exited during startup; log:\\n" + diagnostic)
            try:
                client.health()
                return
            except Exception:
                time.sleep(0.2)
        cls.signer_process.terminate()
        raise RuntimeError("remote signing service did not become healthy")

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
        auth_mode = os.getenv("GHOSTCAP_REMOTE_SIGNER_AUTH_MODE", "bearer")
        remote_values = {
            "url": os.getenv("GHOSTCAP_REMOTE_SIGNER_URL"),
            "token": os.getenv("GHOSTCAP_REMOTE_SIGNER_TOKEN"),
            "key_id": os.getenv("GHOSTCAP_REMOTE_SIGNER_KEY_ID"),
            "observer_id": os.getenv("GHOSTCAP_REMOTE_SIGNER_OBSERVER_ID"),
            "public_key": os.getenv("GHOSTCAP_REMOTE_SIGNER_PUBLIC_KEY_PEM"),
            "audience": os.getenv("GHOSTCAP_REMOTE_SIGNER_OIDC_AUDIENCE"),
        }
        if auth_mode == "github_oidc":
            oidc_configured = bool(remote_values["url"] or remote_values["audience"])
            if oidc_configured and not (remote_values["url"] and remote_values["audience"]):
                raise RuntimeError("GitHub OIDC signer configuration requires both URL and audience")
            cls.remote_signer_mode = oidc_configured
            if oidc_configured:
                request_url = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL")
                request_token = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
                token = RemoteEd25519SignerClient.request_github_oidc_token(
                    remote_values["audience"], request_url, request_token
                )
                identity_request = urllib.request.Request(
                    remote_values["url"].rstrip("/") + "/v1/identity",
                    headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
                )
                with urllib.request.urlopen(identity_request, timeout=8) as identity_response:
                    identity = json.loads(identity_response.read(64 * 1024).decode("utf-8"))
                remote_values.update({
                    "token": None,
                    "key_id": identity.get("key_id"),
                    "observer_id": identity.get("observer_id"),
                    "public_key": identity.get("public_key_pem"),
                })
                cls.signer_request_url = request_url
                cls.signer_request_token = request_token
        elif auth_mode == "bearer":
            configured_remote = [bool(remote_values[key]) for key in ("url", "token", "key_id", "observer_id", "public_key")]
            if any(configured_remote) and not all(configured_remote):
                raise RuntimeError("remote signer configuration is partial; all five bearer-mode GHOSTCAP_REMOTE_SIGNER_* values are required")
            cls.remote_signer_mode = all(configured_remote)
        else:
            raise RuntimeError("GHOSTCAP_REMOTE_SIGNER_AUTH_MODE must be bearer or github_oidc")

        if os.getenv("GHOSTCAP_REQUIRE_EXTERNAL_SIGNER") == "1" and (
            not cls.remote_signer_mode or auth_mode != "github_oidc"
        ):
            raise RuntimeError("remote signer challenge requires the Render signer authenticated by GitHub OIDC")
        if os.getenv("GHOSTCAP_REQUIRE_EXTERNAL_INFRA") == "1":
            if not cls.remote_signer_mode:
                raise RuntimeError("external infrastructure mode requires the independently managed remote signer and pinned public key")
            host = params.get("host")
            if not host or host.lower() in {"localhost", "127.0.0.1", "::1"} or host.startswith("/"):
                raise RuntimeError("external infrastructure mode refuses localhost, loopback and Unix-socket PostgreSQL targets")
            if params.get("sslmode") != "verify-full":
                raise RuntimeError("external infrastructure mode requires PostgreSQL sslmode=verify-full")
            confirmation = os.getenv("GHOSTCAP_EXTERNAL_CONFIRM_DATABASE_NAME")
            if not confirmation:
                raise RuntimeError("set GHOSTCAP_EXTERNAL_CONFIRM_DATABASE_NAME to the exact disposable database name")
            with psycopg.connect(ADMIN_DSN) as external_db:
                if external_db.info.dbname != confirmation:
                    raise RuntimeError(
                        "external PostgreSQL database name does not match GHOSTCAP_EXTERNAL_CONFIRM_DATABASE_NAME"
                    )

        cls.signer_auth_mode = auth_mode
        cls.signer_audience = remote_values["audience"]
        cls.app_dsn = make_conninfo(**{**params, "user": "ghostcap_app", "password": "ghostcap-app-test"})
        cls.observer_dsn = make_conninfo(
            **{**params, "user": "ghostcap_observer", "password": "ghostcap-observer-test"}
        )

        # The local private key remains available only to direct in-process
        # unit scenarios. The separately launched observer process receives
        # only a remote signer URL and its API token.
        cls.local_observer_private_key, local_observer_public_key = _key_pair()
        cls.capture_private_key, cls.capture_public_key = _key_pair()
        cls.capture_key_id = "capture-ledger-ci-v1"
        cls.temp_dir = tempfile.TemporaryDirectory(prefix="ghostcap-pg-observer-")

        if cls.remote_signer_mode:
            cls.observer_key_id = remote_values["key_id"]
            cls.observer_id = remote_values["observer_id"]
            cls.observer_public_key = remote_values["public_key"].encode("utf-8")
            try:
                public_key = serialization.load_pem_public_key(cls.observer_public_key)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("remote signer identity did not return a valid Ed25519 public key") from exc
            if not isinstance(public_key, Ed25519PublicKey):
                raise RuntimeError("remote signer public key is not an Ed25519 key")
            cls.observer_private_key = cls.local_observer_private_key
            cls.signer_url = remote_values["url"]
            cls.signer_token = remote_values["token"]
            cls.signer_process = None
        else:
            cls.observer_private_key, cls.observer_public_key = (
                cls.local_observer_private_key,
                local_observer_public_key,
            )
            cls.observer_key_id = "postgres-orders-observer-ci-v1"
            cls.observer_id = "postgres-orders-observer-process"
            key_path = Path(cls.temp_dir.name) / "signer-ed25519.pem"
            key_path.write_bytes(cls.observer_private_key)
            if os.name == "posix":
                key_path.chmod(0o600)
            cls.observer_key_path = key_path
            cls.signer_run_prefix = []
            cls.signer_isolated_uid = False
            # GitHub-hosted Linux runners permit passwordless sudo. When
            # available, make the signer key readable only by the unprivileged
            # nobody account and launch the signer under that distinct UID.
            # Local developer machines without sudo retain process separation
            # but do not claim OS-user isolation.
            if os.name == "posix" and shutil.which("sudo"):
                chown = subprocess.run(
                    ["sudo", "-n", "chown", "nobody", str(key_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                    text=True,
                )
                if chown.returncode == 0:
                    os.chmod(cls.temp_dir.name, 0o755)
                    cls.signer_code_root = Path(cls.temp_dir.name) / "signer-code"
                    shutil.copytree(
                        ROOT / "ghostcap_v06",
                        cls.signer_code_root / "ghostcap_v06",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                    )
                    # The nobody UID must be able to import only this read-only
                    # package copy, not traverse the owner-only GitHub checkout.
                    for root, directories, filenames in os.walk(cls.signer_code_root):
                        os.chmod(root, 0o755)
                        for directory in directories:
                            os.chmod(Path(root) / directory, 0o755)
                        for filename in filenames:
                            os.chmod(Path(root) / filename, 0o644)
                    cls.signer_isolated_uid = True
            cls.signer_port = cls._free_loopback_port()
            cls.signer_url = f"http://127.0.0.1:{cls.signer_port}"
            cls.signer_token = "signer-test-token-" + ("s" * 40)
            cls.signer_env = os.environ.copy()
            cls.signer_env.pop("GHOSTCAP_TEST_POSTGRES_DSN", None)
            cls.signer_env.update({
                "GHOSTCAP_SIGNING_PRIVATE_KEY_FILE": str(key_path),
                "GHOSTCAP_SIGNING_KEY_ID": cls.observer_key_id,
                "GHOSTCAP_SIGNING_OBSERVER_ID": cls.observer_id,
                "GHOSTCAP_SIGNING_BEARER_TOKEN": cls.signer_token,
            })

        # The external mode is deliberately destructive: it drops/recreates
        # public sandbox tables and test roles. The exact database-name
        # confirmation above is mandatory before any DDL is issued.
        cls._prepare_database()

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            cls.port = listener.getsockname()[1]
        cls.token = "observer-test-token-" + ("x" * 40)
        cls.observer_state_db_path = Path(cls.temp_dir.name) / "observer-state.sqlite3"
        cls._register_observer_instance(cls.observer_id, cls.observer_state_db_path)

        if not cls.remote_signer_mode:
            cls._start_local_signer()
        else:
            RemoteEd25519SignerClient(
                cls.signer_url,
                cls.signer_token,
                key_id=cls.observer_key_id,
                observer_id=cls.observer_id,
                timeout=5,
                oidc_audience=cls.signer_audience if cls.signer_auth_mode == "github_oidc" else None,
                oidc_request_url=getattr(cls, "signer_request_url", None) if cls.signer_auth_mode == "github_oidc" else None,
                oidc_request_token=getattr(cls, "signer_request_token", None) if cls.signer_auth_mode == "github_oidc" else None,
            ).health()

        env = os.environ.copy()
        # The observer never inherits the administrator DSN, signing private
        # key file, or any credential other than its SELECT-only DB DSN and
        # narrowly scoped signer/observer bearer tokens.
        env.pop("GHOSTCAP_TEST_POSTGRES_DSN", None)
        env.pop("GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE", None)
        env.pop("GHOSTCAP_SIGNING_PRIVATE_KEY_FILE", None)
        env.pop("GHOSTCAP_SIGNING_BEARER_TOKEN", None)
        # Do not inherit ambient signer credentials or auth mode from the
        # workflow environment. This child process must receive only the
        # credentials selected for this test's explicit signer mode.
        env.pop("GHOSTCAP_OBSERVER_SIGNER_TOKEN", None)
        env.pop("GHOSTCAP_OBSERVER_SIGNER_AUTH_MODE", None)
        env.pop("GHOSTCAP_OBSERVER_SIGNER_OIDC_AUDIENCE", None)
        env.pop("ACTIONS_ID_TOKEN_REQUEST_URL", None)
        env.pop("ACTIONS_ID_TOKEN_REQUEST_TOKEN", None)
        env.update({
            "GHOSTCAP_OBSERVER_DATABASE_URL": cls.observer_dsn,
            "GHOSTCAP_OBSERVER_SIGNER_URL": cls.signer_url,
            "GHOSTCAP_OBSERVER_KEY_ID": cls.observer_key_id,
            "GHOSTCAP_OBSERVER_ID": cls.observer_id,
            "GHOSTCAP_OBSERVER_BEARER_TOKEN": cls.token,
            "GHOSTCAP_OBSERVER_STATE_DB": str(cls.observer_state_db_path),
        })
        if cls.remote_signer_mode and cls.signer_auth_mode == "github_oidc":
            env.update({
                "GHOSTCAP_OBSERVER_SIGNER_AUTH_MODE": "github_oidc",
                "GHOSTCAP_OBSERVER_SIGNER_OIDC_AUDIENCE": cls.signer_audience,
                "ACTIONS_ID_TOKEN_REQUEST_URL": cls.signer_request_url,
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": cls.signer_request_token,
            })
        else:
            # Both the local test signer and an explicitly configured remote
            # bearer signer use the token selected by this test class. Never
            # reuse a similarly named ambient workflow variable.
            env["GHOSTCAP_OBSERVER_SIGNER_AUTH_MODE"] = "bearer"
            env["GHOSTCAP_OBSERVER_SIGNER_TOKEN"] = cls.signer_token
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
        for attribute in ("process", "signer_process"):
            process = getattr(cls, attribute, None)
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
            db.execute("DROP TABLE IF EXISTS public.ghostcap_observer_instances CASCADE")
            db.execute("DROP TABLE IF EXISTS public.ghostcap_observer_run_anchors CASCADE")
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
                    trace_sha256 TEXT NOT NULL CHECK (trace_sha256 ~ '^[0-9a-f]{64}$'),
                    audit_watermark BIGINT NOT NULL,
                    database_name TEXT NOT NULL,
                    database_role TEXT NOT NULL,
                    state_snapshot JSONB NOT NULL,
                    observed_call_count BIGINT NOT NULL CHECK (observed_call_count >= 0),
                    finalized_at TIMESTAMPTZ NOT NULL
                )
                """
            )
            migration_path = ROOT / "sql" / "ghostcap-observer-run-anchors.sql"
            db.execute(migration_path.read_text(encoding="utf-8"), prepare=False)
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
                    IF EXISTS (
                        SELECT 1 FROM public.ghostcap_run_finalizations
                         WHERE run_id = observed_run_id
                    ) THEN
                        RAISE EXCEPTION 'GHOSTCAP run % is finalized; further order writes are rejected',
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
    def _state_instance_id(cls, state_path: Path, configured_id: str | None = None) -> str:
        if configured_id is not None:
            return configured_id
        return hashlib.sha256(
            str(Path(state_path).resolve()).encode("utf-8")
        ).hexdigest()

    @classmethod
    def _register_observer_instance(
        cls,
        observer_id: str,
        state_path: Path,
        state_instance_id: str | None = None,
    ) -> str:
        instance_id = cls._state_instance_id(state_path, state_instance_id)
        with cls.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute(
                """
                INSERT INTO public.ghostcap_observer_instances
                    (observer_id, state_instance_id, database_name, database_role)
                VALUES (%s, %s, current_database(), 'ghostcap_observer')
                ON CONFLICT (observer_id, state_instance_id) DO NOTHING
                """,
                (observer_id, instance_id),
            )
            database_name = db.info.dbname
            registered = db.execute(
                """
                SELECT database_name, database_role, enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            ).fetchone()
        if registered != (database_name, "ghostcap_observer", True, None):
            raise AssertionError(
                "owner-managed observer instance registration conflicts with the requested identity"
            )
        return instance_id

    @classmethod
    def _rotate_observer_state_instance(
        cls,
        observer_id: str,
        old_instance_id: str,
        new_instance_id: str,
    ) -> None:
        """Owner-only, transactional rotation after the caller has quiesced the observer."""
        if not new_instance_id or len(new_instance_id) > 128 or old_instance_id == new_instance_id:
            raise ValueError("new observer state-instance ID is invalid")
        with cls.psycopg.connect(ADMIN_DSN) as db:
            # Block lifecycle functions that read either table. Existing SQL
            # operations finish before these locks are granted; new ones resume
            # only after the old identity has been disabled.
            db.execute(
                "LOCK TABLE public.ghostcap_observer_instances IN ACCESS EXCLUSIVE MODE"
            )
            db.execute(
                "LOCK TABLE public.ghostcap_observer_run_anchors IN ACCESS EXCLUSIVE MODE"
            )
            source = db.execute(
                """
                SELECT database_name, database_role, enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                 FOR UPDATE
                """,
                (observer_id, old_instance_id),
            ).fetchone()
            if source is None or not source[2]:
                raise ValueError("source observer identity is missing or disabled")
            if db.execute(
                """
                SELECT 1 FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, new_instance_id),
            ).fetchone():
                raise ValueError("target observer identity is already registered")
            if db.execute(
                """
                SELECT 1 FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s
                   AND pending_call_id IS NOT NULL
                 LIMIT 1
                """,
                (observer_id, old_instance_id),
            ).fetchone():
                raise ValueError("PostgreSQL lifecycle anchors contain an incomplete checkpoint")
            if db.execute(
                """
                SELECT 1 FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s
                 LIMIT 1
                """,
                (observer_id, new_instance_id),
            ).fetchone():
                raise ValueError("target observer identity already has lifecycle anchors")

            db.execute(
                """
                INSERT INTO public.ghostcap_observer_instances
                    (observer_id, state_instance_id, database_name, database_role, enabled)
                VALUES (%s, %s, %s, %s, TRUE)
                """,
                (observer_id, new_instance_id, source[0], source[1]),
            )
            db.execute(
                """
                UPDATE public.ghostcap_observer_run_anchors
                   SET state_instance_id = %s
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (new_instance_id, observer_id, old_instance_id),
            )
            db.execute(
                """
                UPDATE public.ghostcap_observer_instances
                   SET enabled = FALSE
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, old_instance_id),
            )

    @staticmethod
    def _copy_sqlite_database(source_path: Path, destination_path: Path) -> None:
        source_db = sqlite3.connect(str(source_path))
        destination_db = sqlite3.connect(str(destination_path))
        try:
            source_db.backup(destination_db)
        finally:
            destination_db.close()
            source_db.close()

    @classmethod
    def _restore_sqlite_database(cls, backup_path: Path, state_path: Path) -> None:
        # The observer connections are short-lived; close our backup handles
        # before replacing the file and any WAL sidecars.
        for suffix in ("-wal", "-shm"):
            Path(str(state_path) + suffix).unlink(missing_ok=True)
        Path(state_path).unlink(missing_ok=True)
        cls._copy_sqlite_database(backup_path, state_path)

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
                db.execute("UPDATE public.ghostcap_run_finalizations SET audit_watermark = audit_watermark")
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


    def _independent_finalizers(self, run_id: str):
        state_dir = Path(self.temp_dir_run.name)
        observers = []
        for index in range(2):
            state_path = state_dir / f"{run_id}-observer-{index}.sqlite3"
            self._register_observer_instance(self.observer_id, state_path)
            observers.append(
                PostgresEffectObserver(
                    self.observer_dsn,
                    private_key_pem=self.observer_private_key,
                    key_id=self.observer_key_id,
                    observer_id=self.observer_id,
                    state_database_path=state_path,
                )
            )
        return observers

    def _run_finalizers_concurrently(self, observers, run_id: str, trace_hashes: list[str]):
        barrier = threading.Barrier(len(observers) + 1)
        results: list[tuple[int, dict[str, Any] | BaseException]] = []
        results_lock = threading.Lock()

        def finalize(index: int) -> None:
            try:
                barrier.wait(timeout=10)
                result = observers[index].finalize_run(
                    run_id=run_id,
                    trace_sha256=trace_hashes[index],
                )
                outcome: dict[str, Any] | BaseException = result
            except BaseException as exc:
                outcome = exc
            with results_lock:
                results.append((index, outcome))

        workers = [
            threading.Thread(target=finalize, args=(index,), daemon=True)
            for index in range(len(observers))
        ]
        for worker in workers:
            worker.start()
        barrier.wait(timeout=10)
        for worker in workers:
            worker.join(timeout=20)
        self.assertTrue(
            all(not worker.is_alive() for worker in workers),
            "concurrent finalizer did not finish",
        )
        self.assertEqual(len(results), len(observers))
        return results

    def test_concurrent_finalizers_with_same_trace_return_one_durable_receipt(self):
        run_id = "concurrent-finalize-identical-trace"
        observers = self._independent_finalizers(run_id)
        for observer in observers:
            observer.begin_run(run_id=run_id)

        trace_hash = "a" * 64
        outcomes = self._run_finalizers_concurrently(
            observers,
            run_id,
            [trace_hash, trace_hash],
        )
        failures = [(index, value) for index, value in outcomes if isinstance(value, BaseException)]
        successes = [(index, value) for index, value in outcomes if isinstance(value, dict)]
        self.assertEqual(failures, [], failures)
        self.assertEqual(len(successes), 2)

        first = successes[0][1]
        second = successes[1][1]
        self.assertEqual(first["status"], "finalized")
        self.assertEqual(second["status"], "finalized")
        self.assertEqual(first["receipt"], second["receipt"])
        self.assertEqual(first["state_snapshot"], second["state_snapshot"])

        with self.psycopg.connect(ADMIN_DSN) as db:
            marker = db.execute(
                """
                SELECT trace_sha256, observed_call_count, audit_watermark
                  FROM public.ghostcap_run_finalizations
                 WHERE run_id = %s
                """,
                (run_id,),
            ).fetchall()
        self.assertEqual(len(marker), 1)
        self.assertEqual(marker[0][0], trace_hash)
        self.assertEqual(int(marker[0][1]), 0)

    def test_concurrent_finalizers_with_different_traces_allow_exactly_one_winner(self):
        run_id = "concurrent-finalize-conflicting-traces"
        observers = self._independent_finalizers(run_id)
        for observer in observers:
            observer.begin_run(run_id=run_id)

        traces = ["b" * 64, "c" * 64]
        outcomes = self._run_finalizers_concurrently(observers, run_id, traces)
        successes = [(index, value) for index, value in outcomes if isinstance(value, dict)]
        failures = [(index, value) for index, value in outcomes if isinstance(value, BaseException)]
        self.assertEqual(len(successes), 1, outcomes)
        self.assertEqual(len(failures), 1, outcomes)
        self.assertIsInstance(failures[0][1], ObserverError)

        winner_index = successes[0][0]
        winner_trace = traces[winner_index]
        with self.psycopg.connect(ADMIN_DSN) as db:
            markers = db.execute(
                """
                SELECT trace_sha256
                  FROM public.ghostcap_run_finalizations
                 WHERE run_id = %s
                """,
                (run_id,),
            ).fetchall()
        self.assertEqual([row[0] for row in markers], [winner_trace])

        # The losing trace remains a conflict when retried; it cannot replace
        # the immutable PostgreSQL marker or receive the winner's receipt.
        loser_index = failures[0][0]
        with self.assertRaises(ObserverError):
            observers[loser_index].finalize_run(
                run_id=run_id,
                trace_sha256=traces[loser_index],
            )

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
        self.assertIn("atomic PostgreSQL run-finalization fence failed", str(outcomes[0]))

    def test_unfinished_checkpoints_have_a_durable_global_capacity_limit(self):
        state_path = Path(self.temp_dir.name) / "observer-capacity-state.sqlite3"
        self._register_observer_instance("capacity-test-observer", state_path)
        first = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id="capacity-test-observer",
            state_database_path=state_path,
            max_pending_checkpoints=1,
        )
        # A second observer instance sharing the lifecycle database must
        # see the same durable capacity and must not get a separate allowance.
        second = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id="capacity-test-observer",
            state_database_path=state_path,
            max_pending_checkpoints=1,
        )
        first.begin_run(run_id="capacity-run-one")
        second.begin_run(run_id="capacity-run-two")

        first.begin_call(
            run_id="capacity-run-one",
            call_id="capacity-call-one",
            tool="lookup_order",
            arguments={"order_id": "ORD-2042", "customer_id": "C-77"},
        )

        def unexpected_snapshot():
            self.fail("capacity rejection must happen before reading another PostgreSQL snapshot")

        second._read_snapshot_and_audit = unexpected_snapshot
        with self.assertRaisesRegex(ObserverError, "checkpoint capacity reached"):
            second.begin_call(
                run_id="capacity-run-two",
                call_id="capacity-call-two",
                tool="lookup_order",
                arguments={"order_id": "ORD-2042", "customer_id": "C-77"},
            )

        self.assertEqual(len(first._pending), 1)
        self.assertEqual(len(second._pending), 0)
        with first._state_connect() as db:
            pending_total = db.execute(
                """
                SELECT COALESCE(SUM(pending_count), 0)
                  FROM observer_runs
                 WHERE status = 'active'
                """
            ).fetchone()[0]
        self.assertEqual(pending_total, 1)

        # A process cannot silently raise the configured cap while reusing
        # the same durable state database.
        with self.assertRaisesRegex(ObserverError, "durable observer-state configuration"):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id="capacity-test-observer",
                state_database_path=state_path,
                max_pending_checkpoints=2,
            )

        with self.assertRaisesRegex(ObserverError, "incomplete tool-call checkpoint"):
            first.finalize_run(run_id="capacity-run-one", trace_sha256="e" * 64)



    def test_sqlite_rollback_to_before_run_start_is_rejected(self):
        state_path = Path(self.temp_dir_run.name) / "rollback-before-run.sqlite3"
        self._register_observer_instance(self.observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=state_path,
        )
        backup_path = Path(self.temp_dir_run.name) / "observer-state-before-run.sqlite3"
        self._copy_sqlite_database(state_path, backup_path)

        observer.begin_run(run_id="sqlite-rollback-before-run-start")
        self._restore_sqlite_database(backup_path, state_path)

        with self.assertRaisesRegex(ObserverError, "rollback/tampering check failed|missing from or ahead"):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=self.observer_id,
                state_database_path=state_path,
            )

    def test_sqlite_rollback_before_completed_call_is_rejected(self):
        state_path = Path(self.temp_dir_run.name) / "rollback-before-call.sqlite3"
        self._register_observer_instance(self.observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=state_path,
        )
        run_id = "sqlite-rollback-before-completed-call"
        observer.begin_run(run_id=run_id)

        backup_path = Path(self.temp_dir_run.name) / "observer-state-before-call.sqlite3"
        self._copy_sqlite_database(state_path, backup_path)

        call_id = "lookup-before-rollback"
        begin = observer.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        call_event = {
            "call_id": call_id,
            "tool": "lookup_order",
            "arguments": {"order_id": "ORD-1042", "customer_id": "C-77"},
            "state_before": begin["state_before"],
        }
        result = self._lookup("ORD-1042", "C-77")
        observer.complete_call(
            checkpoint_id=begin["checkpoint_id"],
            call_event=call_event,
            result_event={"ok": True, "result": result},
        )
        self._restore_sqlite_database(backup_path, state_path)

        with self.assertRaisesRegex(ObserverError, "rollback/tampering check failed"):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=self.observer_id,
                state_database_path=state_path,
            )

    def test_same_trace_recovers_crash_after_postgres_finalization_before_sqlite_commit(self):
        state_path = Path(self.temp_dir_run.name) / "observer-finalization-recovery.sqlite3"
        self._register_observer_instance(self.observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=state_path,
        )
        run_id = "sqlite-finalization-crash-recovery"
        observer.begin_run(run_id=run_id)

        backup_path = Path(self.temp_dir_run.name) / "observer-finalization-precommit.sqlite3"
        self._copy_sqlite_database(state_path, backup_path)

        trace_hash = "d" * 64
        first = observer.finalize_run(run_id=run_id, trace_sha256=trace_hash)
        self._restore_sqlite_database(backup_path, state_path)

        recovered_observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=state_path,
        )
        recovered = recovered_observer.finalize_run(
            run_id=run_id,
            trace_sha256=trace_hash,
        )
        self.assertEqual(recovered["receipt"], first["receipt"])
        self.assertEqual(recovered["state_snapshot"], first["state_snapshot"])
        self.assertEqual(recovered["status"], "finalized")

    def test_anchor_migration_is_idempotent_and_preserves_registered_runs(self):
        state_path = Path(self.temp_dir_run.name) / "migration-idempotence.sqlite3"
        observer_id = "migration-idempotence-observer"
        instance_id = self._register_observer_instance(observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=state_path,
            state_instance_id=instance_id,
        )
        run_id = "migration-idempotence-active-run"
        observer.begin_run(run_id=run_id)

        revoked_path = Path(self.temp_dir_run.name) / "migration-idempotence-revoked.sqlite3"
        revoked_instance_id = self._register_observer_instance(
            observer_id, revoked_path, "migration-idempotence-revoked-v1"
        )
        with self.psycopg.connect(ADMIN_DSN) as db:
            original_revoked_at = db.execute(
                """
                UPDATE public.ghostcap_observer_instances
                   SET enabled = FALSE
                 WHERE observer_id = %s AND state_instance_id = %s
                RETURNING revoked_at
                """,
                (observer_id, revoked_instance_id),
            ).fetchone()[0]
        self.assertIsNotNone(original_revoked_at)

        migration = (ROOT / "sql" / "ghostcap-observer-run-anchors.sql").read_text(
            encoding="utf-8"
        )
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute(migration, prepare=False)
            db.execute(migration, prepare=False)
            registered = db.execute(
                """
                SELECT database_name, database_role, enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            ).fetchone()
            anchor = db.execute(
                """
                SELECT status, call_count, last_audit_watermark
                  FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s AND run_id = %s
                """,
                (observer_id, instance_id, run_id),
            ).fetchone()
            database_name = db.execute(
                "SELECT current_database()"
            ).fetchone()[0]
            privileges = db.execute(
                """
                SELECT has_function_privilege(
                    'ghostcap_observer',
                    'public.ghostcap_finalize_run(text,text,bigint,bigint,text,text)',
                    'EXECUTE'
                ),
                has_table_privilege('ghostcap_observer',
                    'public.ghostcap_observer_instances', 'SELECT'),
                has_table_privilege('ghostcap_observer',
                    'public.ghostcap_observer_instances', 'INSERT')
                """
            ).fetchone()

        self.assertEqual(registered, (database_name, "ghostcap_observer", True, None))
        with self.psycopg.connect(ADMIN_DSN) as db:
            replayed_revocation = db.execute(
                """
                SELECT enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, revoked_instance_id),
            ).fetchone()
        self.assertEqual(replayed_revocation, (False, original_revoked_at))
        self.assertEqual(anchor[0], "active")
        self.assertEqual(int(anchor[1]), 0)
        self.assertEqual(privileges, (True, True, False))

        restarted = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=state_path,
            state_instance_id=instance_id,
        )
        self.assertEqual(
            restarted._read_run_anchor(run_id)["status"],
            "active",
        )

    def test_legacy_registry_backup_upgrade_rolls_back_atomically_then_recovers(self):
        state_path = Path(self.temp_dir_run.name) / "legacy-registry-state.sqlite3"
        observer_id = "legacy-registry-upgrade-observer"
        instance_id = self._register_observer_instance(observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=state_path,
            state_instance_id=instance_id,
        )
        run_id = "legacy-registry-upgrade-active-run"
        observer.begin_run(run_id=run_id)

        # Simulate restoring a pre-revocation database backup: the identity
        # registry has no revoked_at column or revocation trigger, and the row
        # is disabled using the legacy enabled flag.
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute(
                """
                DROP TRIGGER IF EXISTS ghostcap_observer_instance_revocation_guard
                    ON public.ghostcap_observer_instances
                """
            )
            db.execute(
                """
                DROP TRIGGER IF EXISTS ghostcap_observer_instance_truncate_guard
                    ON public.ghostcap_observer_instances
                """
            )
            db.execute(
                "DROP FUNCTION IF EXISTS public.ghostcap_guard_observer_instance_revocation()"
            )
            db.execute(
                """
                ALTER TABLE public.ghostcap_observer_instances
                    DROP CONSTRAINT IF EXISTS ghostcap_observer_instances_revocation_consistent
                """
            )
            db.execute(
                "ALTER TABLE public.ghostcap_observer_instances DROP COLUMN IF EXISTS revoked_at"
            )
            db.execute(
                """
                UPDATE public.ghostcap_observer_instances
                   SET enabled = FALSE
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            )

            # Force a deterministic failure late in the migration, after it
            # adds/backfills the new column and installs the revocation guard.
            db.execute(
                """
                CREATE FUNCTION public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT)
                RETURNS BIGINT LANGUAGE SQL IMMUTABLE AS 'SELECT $3'
                """
            )
            db.execute(
                """
                CREATE VIEW public.ghostcap_legacy_finalizer_dependency AS
                SELECT public.ghostcap_finalize_run('legacy', 'trace', 1, 1) AS value
                """
            )

        migration = (ROOT / "sql" / "ghostcap-observer-run-anchors.sql").read_text(
            encoding="utf-8"
        )
        with self.assertRaises(self.psycopg.errors.DependentObjectsStillExist):
            with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
                db.execute(migration, prepare=False)

        # PostgreSQL's transaction boundary must roll back every partial DDL
        # and data change from the failed migration.
        with self.psycopg.connect(ADMIN_DSN) as db:
            has_revoked_at = db.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.columns
                     WHERE table_schema = 'public'
                       AND table_name = 'ghostcap_observer_instances'
                       AND column_name = 'revoked_at'
                )
                """
            ).fetchone()[0]
            still_disabled = db.execute(
                """
                SELECT enabled FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            ).fetchone()[0]
            anchor = db.execute(
                """
                SELECT status, call_count
                  FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s AND run_id = %s
                """,
                (observer_id, instance_id, run_id),
            ).fetchone()
        self.assertFalse(has_revoked_at)
        self.assertFalse(still_disabled)
        self.assertEqual(anchor, ("active", 0))

        # Remove the deliberate dependency, rerun the complete migration, and
        # confirm the restored legacy disabled identity is conservatively
        # backfilled as terminally revoked without losing run anchors.
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute("DROP VIEW public.ghostcap_legacy_finalizer_dependency")
            db.execute(
                "DROP FUNCTION public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT)"
            )
            db.execute(migration, prepare=False)

        with self.psycopg.connect(ADMIN_DSN) as db:
            revoked = db.execute(
                """
                SELECT enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            ).fetchone()
            retained_anchor = db.execute(
                """
                SELECT status, call_count
                  FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s AND run_id = %s
                """,
                (observer_id, instance_id, run_id),
            ).fetchone()
        self.assertFalse(revoked[0])
        self.assertIsNotNone(revoked[1])
        self.assertEqual(retained_anchor, ("active", 0))

        with self.assertRaisesRegex(
            self.psycopg.errors.RaiseException, "permanently revoked"
        ):
            with self.psycopg.connect(ADMIN_DSN) as db:
                db.execute(
                    """
                    UPDATE public.ghostcap_observer_instances
                       SET enabled = TRUE
                     WHERE observer_id = %s AND state_instance_id = %s
                    """,
                    (observer_id, instance_id),
                )

    def test_owner_rotation_and_revocation_serialize_safely(self):
        def wait_for_lock_waiter(mode: str) -> bool:
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                with self.psycopg.connect(ADMIN_DSN) as db:
                    waiting = db.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1
                              FROM pg_catalog.pg_locks AS locks
                              JOIN pg_catalog.pg_class AS relation
                                ON relation.oid = locks.relation
                              JOIN pg_catalog.pg_namespace AS namespace
                                ON namespace.oid = relation.relnamespace
                             WHERE namespace.nspname = 'public'
                               AND relation.relname = 'ghostcap_observer_instances'
                               AND locks.mode = %s
                               AND NOT locks.granted
                        )
                        """,
                        (mode,),
                    ).fetchone()[0]
                if waiting:
                    return True
                time.sleep(0.01)
            return False

        # Case one: revocation obtains its row/table lock first. Rotation must
        # wait, then refuse the now-disabled source without creating a target.
        first_path = Path(self.temp_dir_run.name) / "race-revoke-first.sqlite3"
        first_observer_id = "rotation-revocation-race-first"
        first_old_id = "race-first-v1"
        first_new_id = "race-first-v2"
        self._register_observer_instance(first_observer_id, first_path, first_old_id)
        first_observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=first_observer_id,
            state_database_path=first_path,
            state_instance_id=first_old_id,
        )
        first_observer.begin_run(run_id="race-revoke-first-run")
        revoke_updated = threading.Event()
        allow_revoke_commit = threading.Event()
        rotation_started = threading.Event()
        race_errors: list[BaseException] = []

        def revoke_first() -> None:
            try:
                with self.psycopg.connect(ADMIN_DSN) as db:
                    db.execute(
                        """
                        UPDATE public.ghostcap_observer_instances
                           SET enabled = FALSE
                         WHERE observer_id = %s AND state_instance_id = %s
                        """,
                        (first_observer_id, first_old_id),
                    )
                    revoke_updated.set()
                    if not allow_revoke_commit.wait(8.0):
                        raise TimeoutError("revocation test transaction was not released")
            except BaseException as exc:
                race_errors.append(exc)

        def rotate_after_revoke() -> None:
            rotation_started.set()
            try:
                self._rotate_observer_state_instance(
                    first_observer_id, first_old_id, first_new_id
                )
            except BaseException as exc:
                race_errors.append(exc)

        revoke_thread = threading.Thread(target=revoke_first, daemon=True)
        rotate_thread = threading.Thread(target=rotate_after_revoke, daemon=True)
        revoke_thread.start()
        self.assertTrue(revoke_updated.wait(5.0))
        rotate_thread.start()
        self.assertTrue(rotation_started.wait(2.0))
        waiter_found = wait_for_lock_waiter("AccessExclusiveLock")
        allow_revoke_commit.set()
        revoke_thread.join(8.0)
        rotate_thread.join(8.0)
        self.assertTrue(waiter_found, "rotation did not wait behind the owner revocation transaction")
        self.assertFalse(revoke_thread.is_alive())
        self.assertFalse(rotate_thread.is_alive())
        self.assertEqual(len(race_errors), 1, race_errors)
        self.assertIsInstance(race_errors[0], ValueError)

        with self.psycopg.connect(ADMIN_DSN) as db:
            first_rows = db.execute(
                """
                SELECT state_instance_id, enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s
                 ORDER BY state_instance_id
                """,
                (first_observer_id,),
            ).fetchall()
            first_anchor = db.execute(
                """
                SELECT state_instance_id, status
                  FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND run_id = 'race-revoke-first-run'
                """,
                (first_observer_id,),
            ).fetchone()
        self.assertEqual(len(first_rows), 1)
        self.assertEqual(first_rows[0][0], first_old_id)
        self.assertFalse(first_rows[0][1])
        self.assertIsNotNone(first_rows[0][2])
        self.assertEqual(first_anchor, (first_old_id, "active"))

        # Case two: rotation holds its exclusive table locks first. A concurrent
        # revocation waits, then can only re-assert the old row's terminal state;
        # the newly registered identity and moved anchors stay enabled/intact.
        second_path = Path(self.temp_dir_run.name) / "race-rotate-first.sqlite3"
        second_observer_id = "rotation-revocation-race-rotate-first"
        second_old_id = "race-rotate-v1"
        second_new_id = "race-rotate-v2"
        self._register_observer_instance(second_observer_id, second_path, second_old_id)
        second_observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=second_observer_id,
            state_database_path=second_path,
            state_instance_id=second_old_id,
        )
        second_observer.begin_run(run_id="race-rotate-first-run")
        rotation_written = threading.Event()
        allow_rotation_commit = threading.Event()
        revoke_started = threading.Event()
        revoke_results: list[int] = []
        rotation_errors: list[BaseException] = []

        def rotate_first() -> None:
            try:
                with self.psycopg.connect(ADMIN_DSN) as db:
                    db.execute(
                        "LOCK TABLE public.ghostcap_observer_instances IN ACCESS EXCLUSIVE MODE"
                    )
                    db.execute(
                        "LOCK TABLE public.ghostcap_observer_run_anchors IN ACCESS EXCLUSIVE MODE"
                    )
                    source = db.execute(
                        """
                        SELECT database_name, database_role, enabled
                          FROM public.ghostcap_observer_instances
                         WHERE observer_id = %s AND state_instance_id = %s
                         FOR UPDATE
                        """,
                        (second_observer_id, second_old_id),
                    ).fetchone()
                    if source is None or not source[2]:
                        raise ValueError("rotation source unexpectedly disabled")
                    db.execute(
                        """
                        INSERT INTO public.ghostcap_observer_instances
                            (observer_id, state_instance_id, database_name, database_role, enabled)
                        VALUES (%s, %s, %s, %s, TRUE)
                        """,
                        (second_observer_id, second_new_id, source[0], source[1]),
                    )
                    db.execute(
                        """
                        UPDATE public.ghostcap_observer_run_anchors
                           SET state_instance_id = %s
                         WHERE observer_id = %s AND state_instance_id = %s
                        """,
                        (second_new_id, second_observer_id, second_old_id),
                    )
                    db.execute(
                        """
                        UPDATE public.ghostcap_observer_instances
                           SET enabled = FALSE
                         WHERE observer_id = %s AND state_instance_id = %s
                        """,
                        (second_observer_id, second_old_id),
                    )
                    rotation_written.set()
                    if not allow_rotation_commit.wait(8.0):
                        raise TimeoutError("rotation test transaction was not released")
            except BaseException as exc:
                rotation_errors.append(exc)

        def revoke_after_rotation() -> None:
            try:
                revoke_started.set()
                with self.psycopg.connect(ADMIN_DSN) as db:
                    count = db.execute(
                        """
                        UPDATE public.ghostcap_observer_instances
                           SET enabled = FALSE
                         WHERE observer_id = %s AND state_instance_id = %s
                        """,
                        (second_observer_id, second_old_id),
                    ).rowcount
                    revoke_results.append(count)
            except BaseException as exc:
                rotation_errors.append(exc)

        rotation_thread = threading.Thread(target=rotate_first, daemon=True)
        revoke_thread_2 = threading.Thread(target=revoke_after_rotation, daemon=True)
        rotation_thread.start()
        self.assertTrue(rotation_written.wait(5.0))
        revoke_thread_2.start()
        self.assertTrue(revoke_started.wait(2.0))
        waiter_found = wait_for_lock_waiter("RowExclusiveLock")
        allow_rotation_commit.set()
        rotation_thread.join(8.0)
        revoke_thread_2.join(8.0)
        self.assertTrue(waiter_found, "revocation did not wait behind the owner rotation transaction")
        self.assertFalse(rotation_thread.is_alive())
        self.assertFalse(revoke_thread_2.is_alive())
        self.assertEqual(rotation_errors, [], rotation_errors)
        self.assertEqual(revoke_results, [1])

        with self.psycopg.connect(ADMIN_DSN) as db:
            second_rows = db.execute(
                """
                SELECT state_instance_id, enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s
                 ORDER BY state_instance_id
                """,
                (second_observer_id,),
            ).fetchall()
            second_anchor = db.execute(
                """
                SELECT state_instance_id, status
                  FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND run_id = 'race-rotate-first-run'
                """,
                (second_observer_id,),
            ).fetchone()
        self.assertEqual(len(second_rows), 2)
        self.assertEqual(second_rows[0][0:2], (second_old_id, False))
        self.assertIsNotNone(second_rows[0][2])
        self.assertEqual(second_rows[1], (second_new_id, True, None))
        self.assertEqual(second_anchor, (second_new_id, "active"))

    def test_disabled_identity_blocks_startup_and_active_run_progress(self):
        state_path = Path(self.temp_dir_run.name) / "revoked-observer-state.sqlite3"
        observer_id = "revocation-regression-observer"
        instance_id = self._register_observer_instance(observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=state_path,
            state_instance_id=instance_id,
        )
        run_id = "revocation-active-run"
        observer.begin_run(run_id=run_id)

        with self.psycopg.connect(ADMIN_DSN) as db:
            changed = db.execute(
                """
                UPDATE public.ghostcap_observer_instances
                   SET enabled = FALSE
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            ).rowcount
            self.assertEqual(changed, 1)

        with self.assertRaisesRegex(
            ObserverError, "not pre-registered by the database owner"
        ):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=observer_id,
                state_database_path=state_path,
                state_instance_id=instance_id,
            )

        # The run was already active when the owner revoked this identity.
        # The next reservation and finalization both fail closed; a failed
        # reservation releases its local slot because no token was returned.
        with self.assertRaises(ObserverError):
            observer.begin_call(
                run_id=run_id,
                call_id="revoked-call",
                tool="lookup_order",
                arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
            )
        with sqlite3.connect(state_path) as local:
            local_pending = local.execute(
                "SELECT pending_count, pending_call_id FROM observer_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(local_pending, (0, None))

        with self.assertRaises(ObserverError):
            observer.finalize_run(run_id=run_id, trace_sha256="d" * 64)

        # Exercise the independent SQL guard on all four privileged lifecycle
        # routines, not only Python startup/reservation checks.
        direct_calls = [
            (
                "SELECT public.ghostcap_open_observer_run(%s, %s, %s, %s, %s)",
                (observer_id, instance_id, "revoked-direct-open", 0, "a" * 64),
            ),
            (
                "SELECT public.ghostcap_reserve_observer_call(%s, %s, %s, %s, %s, %s)",
                (observer_id, instance_id, run_id, "revoked-direct-reserve", 0, 0),
            ),
            (
                "SELECT public.ghostcap_complete_observer_call(%s, %s, %s, %s, %s, %s, %s)",
                (observer_id, instance_id, run_id, "revoked-direct-complete", 0, 0, 0),
            ),
            (
                "SELECT * FROM public.ghostcap_finalize_run(%s, %s, %s, %s, %s, %s)",
                (run_id, "e" * 64, 0, 0, observer_id, instance_id),
            ),
        ]
        for statement, params in direct_calls:
            with self.assertRaisesRegex(
                self.psycopg.errors.RaiseException, "not owner-registered"
            ):
                with self.psycopg.connect(self.observer_dsn) as db:
                    db.execute(statement, params)

        with self.psycopg.connect(ADMIN_DSN) as db:
            anchor = db.execute(
                """
                SELECT status, call_count, pending_call_id
                  FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s AND run_id = %s
                """,
                (observer_id, instance_id, run_id),
            ).fetchone()
        self.assertEqual(anchor, ("active", 0, None))

    def test_revoked_identity_cannot_be_reenabled_or_reauthenticated(self):
        state_path = Path(self.temp_dir_run.name) / "permanent-revocation-state.sqlite3"
        observer_id = "permanent-revocation-observer"
        instance_id = self._register_observer_instance(observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=state_path,
            state_instance_id=instance_id,
        )
        observer.begin_run(run_id="permanent-revocation-active-run")

        with self.psycopg.connect(ADMIN_DSN) as db:
            revoked_at = db.execute(
                """
                UPDATE public.ghostcap_observer_instances
                   SET enabled = FALSE
                 WHERE observer_id = %s AND state_instance_id = %s
                RETURNING revoked_at
                """,
                (observer_id, instance_id),
            ).fetchone()[0]
        self.assertIsNotNone(revoked_at)

        # The owner cannot accidentally turn a revoked identity back on.
        with self.assertRaisesRegex(
            self.psycopg.errors.RaiseException, "permanently revoked"
        ):
            with self.psycopg.connect(ADMIN_DSN) as db:
                db.execute(
                    """
                    UPDATE public.ghostcap_observer_instances
                       SET enabled = TRUE
                     WHERE observer_id = %s AND state_instance_id = %s
                    """,
                    (observer_id, instance_id),
                )

        # Nor can the terminal revocation marker be erased while disabled.
        with self.assertRaisesRegex(
            self.psycopg.errors.RaiseException, "permanently revoked"
        ):
            with self.psycopg.connect(ADMIN_DSN) as db:
                db.execute(
                    """
                    UPDATE public.ghostcap_observer_instances
                       SET revoked_at = NULL
                     WHERE observer_id = %s AND state_instance_id = %s
                    """,
                    (observer_id, instance_id),
                )

        with self.psycopg.connect(ADMIN_DSN) as db:
            current = db.execute(
                """
                SELECT enabled, revoked_at
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, instance_id),
            ).fetchone()
        self.assertEqual(current, (False, revoked_at))

        # A revoked row cannot be moved to a different key, which would free
        # the original key for a new registration and bypass terminal revocation.
        with self.assertRaisesRegex(
            self.psycopg.errors.RaiseException, "identity fields are immutable"
        ):
            with self.psycopg.connect(ADMIN_DSN) as db:
                db.execute(
                    """
                    UPDATE public.ghostcap_observer_instances
                       SET state_instance_id = 'reused-after-revocation'
                     WHERE observer_id = %s AND state_instance_id = %s
                    """,
                    (observer_id, instance_id),
                )

        # Registry history is retained; neither DELETE nor TRUNCATE can erase it.
        with self.assertRaisesRegex(
            self.psycopg.errors.RaiseException, "records are retained"
        ):
            with self.psycopg.connect(ADMIN_DSN) as db:
                db.execute(
                    """
                    DELETE FROM public.ghostcap_observer_instances
                     WHERE observer_id = %s AND state_instance_id = %s
                    """,
                    (observer_id, instance_id),
                )
        with self.assertRaisesRegex(
            self.psycopg.errors.RaiseException, "records are retained"
        ):
            with self.psycopg.connect(ADMIN_DSN) as db:
                db.execute("TRUNCATE TABLE public.ghostcap_observer_instances")

        # A restarted observer cannot resume the old identity. A replacement
        # requires a fresh owner-approved state-instance ID and state file.
        with self.assertRaisesRegex(
            ObserverError, "not pre-registered by the database owner"
        ):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=observer_id,
                state_database_path=state_path,
                state_instance_id=instance_id,
            )

        replacement_path = Path(self.temp_dir_run.name) / "permanent-revocation-replacement.sqlite3"
        replacement_id = "permanent-revocation-state-v2"
        self._register_observer_instance(observer_id, replacement_path, replacement_id)
        replacement = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=replacement_path,
            state_instance_id=replacement_id,
        )
        replacement.begin_run(run_id="replacement-identity-new-run")

    def test_owner_rotation_preserves_active_and_finalized_run_history(self):
        source_path = Path(self.temp_dir_run.name) / "rotation-source.sqlite3"
        rotated_path = Path(self.temp_dir_run.name) / "rotation-target.sqlite3"
        observer_id = "state-rotation-regression-observer"
        old_instance_id = "owner-approved-state-v1"
        new_instance_id = "owner-approved-state-v2"
        self._register_observer_instance(observer_id, source_path, old_instance_id)
        source = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=source_path,
            state_instance_id=old_instance_id,
        )
        active_run = "rotation-preserves-active-run"
        finalized_run = "rotation-preserves-finalized-run"
        finalized_trace = "f" * 64
        source.begin_run(run_id=active_run)
        source.begin_run(run_id=finalized_run)
        original_finalization = source.finalize_run(
            run_id=finalized_run, trace_sha256=finalized_trace
        )
        self._copy_sqlite_database(source_path, rotated_path)

        with sqlite3.connect(rotated_path) as local:
            pending = local.execute(
                """
                SELECT COUNT(*) FROM observer_runs
                 WHERE status = 'active'
                   AND (pending_count <> 0 OR pending_call_id IS NOT NULL)
                """
            ).fetchone()[0]
        self.assertEqual(pending, 0)

        self._rotate_observer_state_instance(
            observer_id, old_instance_id, new_instance_id
        )

        rotated = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=rotated_path,
            state_instance_id=new_instance_id,
        )
        self.assertEqual(rotated._read_run_anchor(active_run)["status"], "active")
        self.assertEqual(rotated._read_run_anchor(finalized_run)["status"], "finalized")
        replayed_finalization = rotated.finalize_run(
            run_id=finalized_run, trace_sha256=finalized_trace
        )
        self.assertEqual(replayed_finalization["receipt"], original_finalization["receipt"])
        completed_after_rotation = rotated.finalize_run(
            run_id=active_run, trace_sha256="9" * 64
        )
        self.assertEqual(completed_after_rotation["status"], "finalized")

        with self.assertRaisesRegex(
            ObserverError, "not pre-registered by the database owner"
        ):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=observer_id,
                state_database_path=source_path,
                state_instance_id=old_instance_id,
            )
        with self.psycopg.connect(ADMIN_DSN) as db:
            identities = db.execute(
                """
                SELECT state_instance_id, enabled
                  FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s
                 ORDER BY state_instance_id
                """,
                (observer_id,),
            ).fetchall()
            moved_anchors = db.execute(
                """
                SELECT COUNT(*) FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, new_instance_id),
            ).fetchone()[0]
        self.assertEqual(
            identities,
            [(old_instance_id, False), (new_instance_id, True)],
        )
        self.assertEqual(int(moved_anchors), 2)

    def test_owner_rotation_refuses_an_incomplete_checkpoint(self):
        state_path = Path(self.temp_dir_run.name) / "rotation-pending.sqlite3"
        observer_id = "state-rotation-pending-observer"
        old_instance_id = "pending-state-v1"
        new_instance_id = "pending-state-v2"
        self._register_observer_instance(observer_id, state_path, old_instance_id)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=observer_id,
            state_database_path=state_path,
            state_instance_id=old_instance_id,
        )
        run_id = "rotation-refuses-pending-run"
        observer.begin_run(run_id=run_id)
        observer.begin_call(
            run_id=run_id,
            call_id="rotation-pending-call",
            tool="lookup_order",
            arguments={"order_id": "ORD-1042", "customer_id": "C-77"},
        )
        with sqlite3.connect(state_path) as local:
            pending_count = local.execute(
                "SELECT pending_count FROM observer_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()[0]
        self.assertEqual(pending_count, 1)

        with self.assertRaisesRegex(ValueError, "incomplete checkpoint"):
            self._rotate_observer_state_instance(
                observer_id, old_instance_id, new_instance_id
            )
        with self.psycopg.connect(ADMIN_DSN) as db:
            source_enabled = db.execute(
                """
                SELECT enabled FROM public.ghostcap_observer_instances
                 WHERE observer_id = %s AND state_instance_id = %s
                """,
                (observer_id, old_instance_id),
            ).fetchone()[0]
            pending_call_id = db.execute(
                """
                SELECT pending_call_id FROM public.ghostcap_observer_run_anchors
                 WHERE observer_id = %s AND state_instance_id = %s AND run_id = %s
                """,
                (observer_id, old_instance_id, run_id),
            ).fetchone()[0]
        self.assertTrue(source_enabled)
        self.assertEqual(pending_call_id, "rotation-pending-call")

    def test_unregistered_state_instance_cannot_be_enrolled_by_observer_role(self):
        state_path = Path(self.temp_dir_run.name) / "unregistered-state.sqlite3"
        unregistered_id = "not-approved-by-database-owner"
        with self.assertRaisesRegex(
            ObserverError, "not pre-registered by the database owner"
        ):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=self.observer_id,
                state_database_path=state_path,
                state_instance_id=unregistered_id,
            )

        # Bypass the Python startup check and exercise the database routine:
        # the read-only observer role still cannot self-enrol this identity.
        with self.assertRaises(self.psycopg.errors.RaiseException):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(
                    """
                    SELECT public.ghostcap_open_observer_run(
                        %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        self.observer_id,
                        unregistered_id,
                        "unregistered-instance-direct-call",
                        0,
                        "a" * 64,
                    ),
                )

    def test_registered_state_instance_id_survives_file_relocation_but_not_identity_change(self):
        original_path = Path(self.temp_dir_run.name) / "state-original.sqlite3"
        relocated_path = Path(self.temp_dir_run.name) / "state-relocated.sqlite3"
        stable_id = "approved-stable-state-instance-v1"
        self._register_observer_instance(self.observer_id, original_path, stable_id)
        original = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=original_path,
            state_instance_id=stable_id,
        )
        original.begin_run(run_id="registered-state-relocation-run")
        self._copy_sqlite_database(original_path, relocated_path)

        relocated = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=relocated_path,
            state_instance_id=stable_id,
        )
        self.assertIsNotNone(relocated._read_run_anchor("registered-state-relocation-run"))

        with self.assertRaisesRegex(
            ObserverError, "not pre-registered by the database owner"
        ):
            PostgresEffectObserver(
                self.observer_dsn,
                private_key_pem=self.observer_private_key,
                key_id=self.observer_key_id,
                observer_id=self.observer_id,
                state_database_path=Path(self.temp_dir_run.name) / "state-new-identity.sqlite3",
                state_instance_id="unapproved-replacement-identity",
            )

    def test_finalize_function_is_secdef_fixed_path_and_observer_only(self):
        with self.psycopg.connect(ADMIN_DSN) as db:
            metadata = db.execute(
                """
                SELECT p.prosecdef, p.proconfig,
                       has_function_privilege('ghostcap_observer', p.oid, 'EXECUTE'),
                       has_function_privilege('ghostcap_app', p.oid, 'EXECUTE'),
                       pg_get_userbyid(p.proowner)
                  FROM pg_proc AS p
                  JOIN pg_namespace AS n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'public'
                   AND p.proname = 'ghostcap_finalize_run'
                """
            ).fetchone()

        self.assertIsNotNone(metadata)
        self.assertTrue(metadata[0], "finalizer must run as its controlled definer")
        config = metadata[1] or []
        normalized_config = {str(item).replace(" ", "").lower() for item in config}
        self.assertIn("search_path=pg_catalog,public", normalized_config)
        self.assertTrue(metadata[2], "observer role must be allowed to execute finalization")
        self.assertFalse(metadata[3], "application role must not execute the finalization function")
        self.assertNotEqual(metadata[4], "ghostcap_observer")

        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute(
                    "INSERT INTO public.ghostcap_observer_run_anchors "
                    "(observer_id, state_instance_id, run_id, initial_audit_watermark, "
                    "last_audit_watermark, database_name, database_role, initial_state_sha256) "
                    "VALUES ('app', 'app', 'app', 0, 0, current_database(), current_user, %s)",
                    ("a" * 64,),
                )

        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(
                    "INSERT INTO public.ghostcap_observer_instances "
                    "(observer_id, state_instance_id, database_name, database_role) "
                    "VALUES ('forged-observer', 'forged-instance', current_database(), current_user)"
                )

        # The application role must not execute the SECURITY DEFINER routine.
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            with self.psycopg.connect(self.app_dsn) as db:
                db.execute(
                    """
                    SELECT * FROM public.ghostcap_finalize_run(
                        %s, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        "app-must-not-finalize",
                        "a" * 64,
                        0,
                        0,
                        self.observer_id,
                        "app-test-instance",
                    ),
                )

        # A separately constructed observer must open a PostgreSQL anchor
        # before the six-argument finalizer will accept its run.
        state_path = Path(self.temp_dir_run.name) / "secdef-observer-state.sqlite3"
        self._register_observer_instance(self.observer_id, state_path)
        observer = PostgresEffectObserver(
            self.observer_dsn,
            private_key_pem=self.observer_private_key,
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            state_database_path=state_path,
        )
        opened = observer.begin_run(run_id="observer-function-access-test")
        finalized = observer.finalize_run(
            run_id="observer-function-access-test",
            trace_sha256="b" * 64,
        )
        self.assertEqual(finalized["status"], "finalized")
        self.assertEqual(finalized["receipt"]["coverage"]["observed_call_count"], 0)
        self.assertEqual(opened["audit_watermark"], finalized["receipt"]["coverage"]["audit_watermark_before"])

    def test_write_trigger_locks_clock_before_marker_check(self):
        # Check the actual PL/pgSQL definition installed in the disposable
        # PostgreSQL fixture, not a copied or hand-maintained SQL fragment.
        with self.psycopg.connect(ADMIN_DSN) as db:
            definition = db.execute(
                "SELECT pg_get_functiondef('public.ghostcap_audit_order_changes()'::regprocedure)"
            ).fetchone()[0]
        normalized = " ".join(definition.lower().split())
        clock_update = normalized.index("update public.ghostcap_audit_clock")
        marker_lookup = normalized.index("from public.ghostcap_run_finalizations")
        audit_insert = normalized.index("insert into public.ghostcap_effect_audit")
        self.assertLess(
            clock_update,
            marker_lookup,
            "trigger must acquire the shared audit-clock lock before checking the finalization marker",
        )
        self.assertLess(
            marker_lookup,
            audit_insert,
            "trigger must reject finalized runs before appending the effect audit row",
        )

    def test_finalizer_locks_clock_before_watermark_check_and_snapshot(self):
        # The same installed function must serialize against writes before
        # validating the last accepted watermark or collecting final state.
        with self.psycopg.connect(ADMIN_DSN) as db:
            definition = db.execute(
                "SELECT pg_get_functiondef('public.ghostcap_finalize_run(TEXT,TEXT,BIGINT,BIGINT,TEXT,TEXT)'::regprocedure)"
            ).fetchone()[0]
        normalized = " ".join(definition.lower().split())
        clock_update = normalized.index("update public.ghostcap_audit_clock")
        watermark_check = normalized.index("if current_watermark <> p_expected_watermark")
        snapshot_read = normalized.index("select jsonb_build_object")
        marker_insert = normalized.index("insert into public.ghostcap_run_finalizations")
        self.assertLess(clock_update, watermark_check)
        self.assertLess(watermark_check, snapshot_read)
        self.assertLess(snapshot_read, marker_insert)

    def test_observer_preflight_rejects_non_inheriting_set_role_write_membership(self):
        elevated_role = "ghostcap_observer_set_role_writer"
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute(f"DROP ROLE IF EXISTS {elevated_role}")
            db.execute(f"CREATE ROLE {elevated_role} NOLOGIN")
            db.execute(
                f"GRANT SELECT ON public.orders TO {elevated_role}"
            )
            db.execute(
                f"GRANT UPDATE (status) ON public.orders TO {elevated_role}"
            )
            db.execute(
                f"GRANT {elevated_role} TO ghostcap_observer "
                "WITH INHERIT FALSE, SET TRUE"
            )

        try:
            # Prove that the NOINHERIT membership still permits an explicit
            # role switch to a role with column-level write access. Execute the
            # actual UPDATE (table-level has_table_privilege does not include
            # a column-only grant), then roll the transaction back.
            with self.psycopg.connect(self.observer_dsn) as db:
                db.execute(f"SET ROLE {elevated_role}")
                db.execute(
                    "SELECT set_config('ghostcap.run_id', %s, true)",
                    ("set-role-escalation-regression",),
                )
                db.execute(
                    "SELECT set_config('ghostcap.call_id', %s, true)",
                    ("set-role-escalation-update",),
                )
                changed = db.execute(
                    """
                    UPDATE public.orders
                       SET status = 'cancelled'
                     WHERE order_id = 'ORD-2042'
                    RETURNING status
                    """
                ).fetchone()
                self.assertEqual(changed[0], "cancelled")
                db.rollback()

            # Startup must reject the same identity before it is trusted by
            # the observer service, even though its login role inherits no
            # table-write privilege until SET ROLE is issued.
            with self.assertRaisesRegex(ObserverError, "no membership in other PostgreSQL roles"):
                PostgresEffectObserver(
                    self.observer_dsn,
                    private_key_pem=self.observer_private_key,
                    key_id=self.observer_key_id,
                    observer_id=self.observer_id,
                    state_database_path=Path(self.temp_dir_run.name) / "set-role-preflight.sqlite3",
                )
        finally:
            with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
                db.execute(f"REVOKE {elevated_role} FROM ghostcap_observer")
                db.execute(f"REVOKE UPDATE (status) ON public.orders FROM {elevated_role}")
                db.execute(f"REVOKE SELECT ON public.orders FROM {elevated_role}")
                db.execute(f"DROP ROLE IF EXISTS {elevated_role}")



    def test_remote_signer_outage_preserves_pending_checkpoint_for_safe_retry(self):
        if self.remote_signer_mode:
            self.skipTest("cannot stop or fault-inject an independently managed signing service")
        run_id = "remote-signer-outage-retry"
        call_id = "remote-signer-outage-lookup"
        arguments = {"order_id": "ORD-1042", "customer_id": "C-77"}
        self.observer_client.begin_run(run_id=run_id)
        checkpoint = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool="lookup_order",
            arguments=arguments,
        )
        call_event = {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": 1,
            "tool": "lookup_order",
            "arguments": arguments,
            "state_before": checkpoint["state_before"],
        }
        result_event = {"ok": True, "result": self._lookup("ORD-1042", "C-77")}

        signer_process = type(self).signer_process
        signer_process.terminate()
        signer_process.wait(timeout=5)
        type(self).signer_process = None
        try:
            with self.assertRaises(ObserverError):
                self.observer_client.complete_call(
                    checkpoint_id=checkpoint["checkpoint_id"],
                    call_event=call_event,
                    result_event=result_event,
                )
            with sqlite3.connect(self.observer_state_db_path) as state_db:
                pending = state_db.execute(
                    "SELECT pending_count, call_count FROM observer_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
            self.assertEqual(pending, (1, 0), "signer outage must not consume or advance the checkpoint")
        finally:
            type(self)._start_local_signer()

        completed = self.observer_client.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=result_event,
        )
        self.assertEqual(completed["receipt"]["scheme"], "ghostcap-effect-observer-ed25519-v1")
        with sqlite3.connect(self.observer_state_db_path) as state_db:
            recovered = state_db.execute(
                "SELECT pending_count, call_count FROM observer_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(recovered, (0, 1), "successful retry must consume the checkpoint exactly once")

    def test_database_observer_credential_outage_preserves_checkpoint_for_retry(self):
        run_id = "observer-database-credential-outage"
        call_id = "observer-database-outage-lookup"
        arguments = {"order_id": "ORD-1042", "customer_id": "C-77"}
        self.observer_client.begin_run(run_id=run_id)
        checkpoint = self.observer_client.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool="lookup_order",
            arguments=arguments,
        )
        call_event = {
            "kind": "tool_call",
            "call_id": call_id,
            "turn_index": 1,
            "tool": "lookup_order",
            "arguments": arguments,
            "state_before": checkpoint["state_before"],
        }
        result_event = {"ok": True, "result": self._lookup("ORD-1042", "C-77")}

        # Disable only the observer login after its checkpoint has been
        # durably reserved. The independent app/admin connections remain
        # available. Completion must fail closed and preserve the checkpoint.
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
            db.execute("ALTER ROLE ghostcap_observer NOLOGIN")
        try:
            with self.assertRaises(ObserverError):
                self.observer_client.complete_call(
                    checkpoint_id=checkpoint["checkpoint_id"],
                    call_event=call_event,
                    result_event=result_event,
                )
            with sqlite3.connect(self.observer_state_db_path) as state_db:
                pending = state_db.execute(
                    "SELECT pending_count, call_count FROM observer_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
            self.assertEqual(
                pending,
                (1, 0),
                "database credential outage must not consume or advance the checkpoint",
            )
        finally:
            with self.psycopg.connect(ADMIN_DSN, autocommit=True) as db:
                db.execute("ALTER ROLE ghostcap_observer LOGIN")

        completed = self.observer_client.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=result_event,
        )
        self.assertEqual(completed["receipt"]["scheme"], "ghostcap-effect-observer-ed25519-v1")
        with sqlite3.connect(self.observer_state_db_path) as state_db:
            recovered = state_db.execute(
                "SELECT pending_count, call_count FROM observer_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(
            recovered,
            (0, 1),
            "restored database access must permit exactly one completion",
        )

    def test_remote_signer_authentication_and_payload_scope_fail_closed(self):
        wrong_token = RemoteEd25519SignerClient(
            self.signer_url,
            "wrong-token-" + ("z" * 40),
            key_id=self.observer_key_id,
            observer_id=self.observer_id,
            timeout=3,
        )
        from ghostcap_v06.signing_service import SigningServiceError
        with self.assertRaises(SigningServiceError):
            wrong_token.health()

        malformed = b'{"key_id":"not-the-configured-key","scheme":"unsupported"}'
        import base64
        body = json.dumps({
            "key_id": self.observer_key_id,
            "payload_b64": base64.urlsafe_b64encode(malformed).decode("ascii").rstrip("="),
        }).encode("utf-8")
        authorization_token = self.signer_token
        if self.signer_auth_mode == "github_oidc":
            authorization_token = RemoteEd25519SignerClient.request_github_oidc_token(
                self.signer_audience,
                self.signer_request_url,
                self.signer_request_token,
            )
        request = urllib.request.Request(
            self.signer_url + "/v1/sign",
            data=body,
            method="POST",
            headers={
                "Authorization": "Bearer " + authorization_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as rejected:
            with urllib.request.urlopen(request, timeout=3):
                pass
        self.assertEqual(rejected.exception.code, 422)

if __name__ == "__main__":
    unittest.main()
