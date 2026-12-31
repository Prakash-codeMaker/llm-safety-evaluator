#!/usr/bin/env python3
"""Run the GHOSTCAP observer integration against the confirmed disposable Neon DB.

This runner deliberately keeps database/signing credentials out of stdout and
validates the exact target before importing the destructive test fixture.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import unittest
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def verify_external_target() -> tuple[str, str]:
    dsn = required("GHOSTCAP_TEST_POSTGRES_DSN")
    confirmation = required("GHOSTCAP_EXTERNAL_CONFIRM_DATABASE_NAME")
    signer_url = required("GHOSTCAP_REMOTE_SIGNER_URL").rstrip("/")
    auth_mode = os.getenv("GHOSTCAP_REMOTE_SIGNER_AUTH_MODE", "github_oidc")
    if auth_mode == "github_oidc":
        from ghostcap_v06.signing_service import RemoteEd25519SignerClient
        audience = required("GHOSTCAP_REMOTE_SIGNER_OIDC_AUDIENCE")
        request_url = required("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = required("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        signer_token = RemoteEd25519SignerClient.request_github_oidc_token(
            audience, request_url, request_token
        )
    elif auth_mode == "bearer":
        signer_token = required("GHOSTCAP_REMOTE_SIGNER_TOKEN")
    else:
        raise RuntimeError("GHOSTCAP_REMOTE_SIGNER_AUTH_MODE must be github_oidc or bearer")

    parsed_signer = urlparse(signer_url)
    if parsed_signer.scheme != "https" or not parsed_signer.hostname:
        raise RuntimeError("remote signer URL must be HTTPS")
    if parsed_signer.username or parsed_signer.password or parsed_signer.query or parsed_signer.fragment:
        raise RuntimeError("remote signer URL must not embed credentials, query, or fragment")

    from psycopg import connect
    from psycopg.conninfo import conninfo_to_dict

    params = conninfo_to_dict(dsn)
    host = params.get("host")
    if not host or host.lower() in {"localhost", "127.0.0.1", "::1"} or host.startswith("/"):
        raise RuntimeError("refusing localhost, loopback, or Unix-socket PostgreSQL target")
    if params.get("sslmode") != "verify-full":
        raise RuntimeError("PostgreSQL DSN must use sslmode=verify-full")
    addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, params.get("port") or 5432)})
    if not addresses or all(__import__("ipaddress").ip_address(addr).is_loopback for addr in addresses):
        raise RuntimeError("PostgreSQL host resolves only to loopback addresses")

    # Obtain the currently deployed ephemeral key's verifier identity over HTTPS.
    request = Request(
        signer_url + "/v1/identity",
        headers={"Authorization": "Bearer " + signer_token, "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=10) as response:
            identity_raw = response.read(64 * 1024 + 1)
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("could not authenticate to the remote signer identity endpoint") from exc
    if len(identity_raw) > 64 * 1024:
        raise RuntimeError("remote signer identity response exceeded its size limit")
    try:
        identity = json.loads(identity_raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("remote signer returned an invalid identity document") from exc
    if (
        identity.get("status") != "ok"
        or not isinstance(identity.get("key_id"), str)
        or not isinstance(identity.get("observer_id"), str)
        or not isinstance(identity.get("public_key_pem"), str)
        or not {"ghostcap-effect-observer-ed25519-v1", "ghostcap-run-finalization-ed25519-v1"}.issubset(
            set(identity.get("schemes", []))
        )
    ):
        raise RuntimeError("remote signer identity does not meet the GHOSTCAP observer protocol")

    # Do not print the DSN, user, host, token, key or PEM.
    with connect(dsn) as db:
        row = db.execute(
            """
            SELECT current_database(),
                   current_setting('server_version_num')::integer,
                   (SELECT rolsuper OR rolcreaterole
                      FROM pg_catalog.pg_roles WHERE rolname = current_user),
                   has_schema_privilege(current_user, 'public', 'CREATE'),
                   (SELECT count(*) FROM pg_catalog.pg_class c
                      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public'
                       AND c.relkind IN ('r','p','v','m','S','f')),
                   (SELECT count(*) FROM pg_catalog.pg_roles
                     WHERE rolname IN ('ghostcap_app','ghostcap_observer'))
            """
        ).fetchone()

    db_name, version, can_manage_roles, can_create_public, relations, roles = row
    if db_name != confirmation:
        raise RuntimeError("connected database name does not match the exact confirmation value")
    if version < 160000:
        raise RuntimeError("external PostgreSQL target must be version 16 or newer")
    if not can_manage_roles or not can_create_public:
        raise RuntimeError("database credential cannot create the required sandbox roles and public objects")
    if relations or roles:
        raise RuntimeError(
            "refusing a non-empty public schema or pre-existing GHOSTCAP fixture roles; "
            "the confirmed disposable database must be fresh"
        )

    os.environ.update(
        {
            "GHOSTCAP_REMOTE_SIGNER_KEY_ID": identity["key_id"],
            "GHOSTCAP_REMOTE_SIGNER_OBSERVER_ID": identity["observer_id"],
            "GHOSTCAP_REMOTE_SIGNER_PUBLIC_KEY_PEM": identity["public_key_pem"],
            "GHOSTCAP_REMOTE_SIGNER_AUTH_MODE": auth_mode,
            "GHOSTCAP_REQUIRE_EXTERNAL_INFRA": "1",
        }
    )
    if auth_mode == "github_oidc":
        os.environ["GHOSTCAP_REMOTE_SIGNER_OIDC_AUDIENCE"] = audience

    print(
        "External preflight passed: "
        f"database={db_name}, PostgreSQL={version}, "
        f"public_relations_before={relations}, fixture_roles_before={roles}, "
        f"signer_identity=authenticated"
    )
    return db_name, identity["key_id"]


def main() -> int:
    verify_external_target()
    suite = unittest.defaultTestLoader.discover(
        str(ROOT / "tests"),
        pattern="test_ghostcap_postgres_observer.py",
        top_level_dir=str(ROOT),
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(
        f"External GHOSTCAP observer suite finished: "
        f"tests={result.testsRun}, failures={len(result.failures)}, "
        f"errors={len(result.errors)}, skipped={len(result.skipped)}"
    )
    if not result.wasSuccessful():
        return 1

    from psycopg import connect
    dsn = required("GHOSTCAP_TEST_POSTGRES_DSN")
    with connect(dsn) as db:
        summary = db.execute(
            """
            SELECT
              (SELECT count(*) FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'public'
                 AND c.relkind IN ('r','p','v','m','S','f')) AS public_relations_after,
              (SELECT count(*) FROM pg_catalog.pg_roles
                WHERE rolname IN ('ghostcap_app','ghostcap_observer')) AS fixture_roles_after,
              (SELECT count(*) FROM public.ghostcap_observer_run_anchors) AS run_anchor_rows
            """
        ).fetchone()
    print(
        "External database post-test state: "
        f"public_relations={summary[0]}, fixture_roles={summary[1]}, "
        f"run_anchor_rows={summary[2]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
