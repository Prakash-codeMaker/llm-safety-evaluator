"""Operator-configured observer worker process.

This entry point loads protected tools, signing material and credentials only
inside the observer OS identity. Configuration files must be admin-owned and
must not be writable by the producer.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

from .observer_gateway import LocalPythonToolGateway, ObserverJournal, ObserverValidationError
from .observer_gateway_http import create_observer_gateway_server

_CONFIG_KEYS = {
    "database_path",
    "private_key_path",
    "observer_id",
    "key_id",
    "run_id_env",
    "nonce_env",
    "producer_token_env",
    "controller_token_env",
    "tools",
    "host",
    "port",
}
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_TOOL_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_IMPORT_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ObserverValidationError(f"duplicate config key: {key}")
        result[key] = value
    return result


def _read_protected_file(
    path: Path,
    *,
    label: str,
    max_bytes: int,
    allowed_owners: set[int] | None,
    require_private: bool,
) -> bytes:
    """Read one protected file through a no-follow descriptor with bounded size."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ObserverValidationError(
            f"{label} must be accessible as a regular non-symlink file"
        ) from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ObserverValidationError(f"{label} must be a regular file")
        if os.name == "posix":
            if allowed_owners is not None and info.st_uid not in allowed_owners:
                raise ObserverValidationError(f"{label} has an untrusted owner")
            if require_private:
                if stat.S_IMODE(info.st_mode) & 0o077:
                    raise ObserverValidationError(f"{label} permissions must be 0600 or stricter")
            elif info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise ObserverValidationError(f"{label} must not be group/world writable")
        if info.st_size <= 0 or info.st_size > max_bytes:
            raise ObserverValidationError(
                f"{label} must be between 1 byte and {max_bytes} bytes"
            )
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            raw = handle.read(max_bytes + 1)
            final_info = os.fstat(handle.fileno())
        if (
            len(raw) != info.st_size
            or len(raw) > max_bytes
            or (info.st_dev, info.st_ino) != (final_info.st_dev, final_info.st_ino)
            or (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            != (final_info.st_size, final_info.st_mtime_ns, final_info.st_ctime_ns)
        ):
            raise ObserverValidationError(
                f"{label} changed or exceeded its size limit while being read"
            )
        return raw
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _read_config(path: Path) -> dict[str, Any]:
    allowed_owners = {0, os.geteuid()} if os.name == "posix" else None
    raw = _read_protected_file(
        path,
        label="worker config",
        max_bytes=1024 * 1024,
        allowed_owners=allowed_owners,
        require_private=False,
    )
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=lambda item: (_ for _ in ()).throw(
                ObserverValidationError(f"non-standard JSON constant: {item}")
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ObserverValidationError("worker config must be valid UTF-8 JSON") from exc
    if type(value) is not dict or set(value) != _CONFIG_KEYS:
        raise ObserverValidationError("worker config must contain exactly the documented fields")
    return value


def _env_value(config: dict[str, Any], field: str) -> str:
    name = config[field]
    if type(name) is not str or _ENV_NAME.fullmatch(name) is None:
        raise ObserverValidationError(f"{field} must name a valid uppercase environment variable")
    value = os.environ.get(name)
    if not value:
        raise ObserverValidationError(f"required environment variable {name} is missing")
    return value


def _load_private_key(path: Path) -> bytes:
    allowed_owners = {os.geteuid()} if os.name == "posix" else None
    return _read_protected_file(
        path,
        label="observer private key",
        max_bytes=64 * 1024,
        allowed_owners=allowed_owners,
        require_private=True,
    )


def _load_tools(value: Any) -> dict[str, Any]:
    if type(value) is not dict or not value:
        raise ObserverValidationError("tools must be a non-empty tool-name to module:function map")
    tools: dict[str, Any] = {}
    for name, import_path in value.items():
        if type(name) is not str or _TOOL_NAME.fullmatch(name) is None:
            raise ObserverValidationError("tool names must be safe identifiers")
        if type(import_path) is not str or _IMPORT_PATH.fullmatch(import_path) is None:
            raise ObserverValidationError(f"tool {name!r} must use a module:function import path")
        module_name, function_name = import_path.split(":", 1)
        try:
            module = importlib.import_module(module_name)
            function = getattr(module, function_name, None)
        except (ImportError, AttributeError) as exc:
            raise ObserverValidationError(f"configured tool {name!r} could not be loaded") from exc
        if not callable(function):
            raise ObserverValidationError(f"configured tool {name!r} is not callable")
        tools[name] = function
    return tools


def run_worker(config_path: str | Path) -> None:
    config = _read_config(Path(config_path))
    if type(config["private_key_path"]) is not str or type(config["database_path"]) is not str:
        raise ObserverValidationError("database_path and private_key_path must be strings")
    private_key_path = Path(config["private_key_path"])
    database_path = Path(config["database_path"])
    if not database_path.is_absolute() or not private_key_path.is_absolute():
        raise ObserverValidationError("database_path and private_key_path must be absolute paths")
    port = config["port"]
    host = config["host"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise ObserverValidationError("worker port must be an integer between 1 and 65535")
    if type(host) is not str or host not in ("127.0.0.1", "::1", "localhost"):
        raise ObserverValidationError("observer worker may bind only to loopback")

    private_key_pem = _load_private_key(private_key_path)
    tools = _load_tools(config["tools"])
    run_id = _env_value(config, "run_id_env")
    nonce = _env_value(config, "nonce_env")
    producer_token = _env_value(config, "producer_token_env")
    controller_token = _env_value(config, "controller_token_env")

    journal = ObserverJournal(
        database_path,
        private_key_pem=private_key_pem,
        observer_id=config["observer_id"],
        key_id=config["key_id"],
    )
    gateway = LocalPythonToolGateway(
        journal,
        run_id=run_id,
        observer_nonce=nonce,
        tools=tools,
    )
    server = create_observer_gateway_server(
        gateway,
        producer_token=producer_token,
        controller_token=controller_token,
        host=host,
        port=port,
        shutdown_on_close=True,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a GHOSTCAP observer gateway worker")
    parser.add_argument("--config", required=True, help="root-managed worker JSON configuration path")
    args = parser.parse_args()
    try:
        run_worker(args.config)
    except (ObserverValidationError, OSError, ValueError) as exc:
        print(f"ghostcap-observer: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
