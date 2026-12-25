"""Linux OS-identity integration test for the isolated observer boundary.

Run as root (the dedicated GitHub Actions job uses sudo). The test forks three
processes: a protected backend service, an observer worker and an untrusted
producer, each with distinct numeric UIDs/GIDs. The producer can invoke the
observer HTTP gateway but cannot read the signing key, connect to the backend
Unix socket, or signal the observer process directly.
"""
from __future__ import annotations

import json
import os
import secrets
import select
import signal
import socket
import sqlite3
import stat
import sys
import tempfile
import shutil
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverJournal,
    verify_observer_stream,
)
from ghostcap_v06.observer_gateway_http import (
    ObserverGatewayController,
    RemotePythonToolGateway,
)

_RUN_ID = "os-isolation-run"


def _drop_identity(uid: int, gid: int) -> None:
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


def _send_line(fd: int, value: dict) -> None:
    os.write(fd, json.dumps(value, separators=(",", ":")).encode("utf-8") + b"\n")


def _read_ready(fd: int, *, timeout: float = 10.0) -> bytes:
    ready, _, _ = select.select([fd], [], [], timeout)
    if not ready:
        raise AssertionError("child process did not become ready before timeout")
    return os.read(fd, 4096).strip()


def _backend_process(sock_path: str, ready_fd: int, uid: int, gid: int) -> None:
    try:
        _drop_identity(uid, gid)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        os.chmod(sock_path, 0o600)
        server.listen(8)
        os.write(ready_fd, b"ready\n")
        while True:
            conn, _ = server.accept()
            with conn:
                request = b""
                while b"\n" not in request:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    request += chunk
                value = json.loads(request.split(b"\n", 1)[0].decode("utf-8"))
                result = {"record_id": value["record_id"], "found": True}
                conn.sendall(json.dumps(result, separators=(",", ":")).encode("utf-8") + b"\n")
    except BaseException as exc:
        try:
            os.write(ready_fd, f"error:{type(exc).__name__}:{exc}\n".encode("utf-8")[:1024])
        except OSError:
            pass
        os._exit(1)


def _observer_process(
    *,
    private_key_path: str,
    database_path: str,
    backend_socket: str,
    host: str,
    port: int,
    nonce: str,
    producer_token: str,
    controller_token: str,
    ready_fd: int,
    uid: int,
    gid: int,
) -> None:
    try:
        _drop_identity(uid, gid)
        private_key = Path(private_key_path).read_bytes()
        journal = ObserverJournal(
            database_path,
            private_key_pem=private_key,
            observer_id="os-isolated-observer",
            key_id="os-isolation-key-1",
        )

        def lookup_record(record_id: str) -> dict:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                client.connect(backend_socket)
                client.sendall(
                    json.dumps({"record_id": record_id}, separators=(",", ":")).encode("utf-8") + b"\n"
                )
                response = b""
                while b"\n" not in response:
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    response += chunk
                return json.loads(response.split(b"\n", 1)[0].decode("utf-8"))
            finally:
                client.close()

        gateway = LocalPythonToolGateway(
            journal,
            run_id=_RUN_ID,
            observer_nonce=nonce,
            tools={"lookup_record": lookup_record},
        )
        from ghostcap_v06.observer_gateway_http import create_observer_gateway_server

        server = create_observer_gateway_server(
            gateway,
            producer_token=producer_token,
            controller_token=controller_token,
            host=host,
            port=port,
            shutdown_on_close=True,
        )
        os.write(ready_fd, b"ready\n")
        server.serve_forever()
        server.server_close()
        os._exit(0)
    except BaseException as exc:
        try:
            os.write(ready_fd, f"error:{type(exc).__name__}:{exc}\n".encode("utf-8")[:1024])
        except OSError:
            pass
        os._exit(1)


def _producer_process(
    *,
    private_key_path: str,
    database_path: str,
    backend_socket: str,
    base_url: str,
    producer_token: str,
    observer_pid: int,
    result_fd: int,
    uid: int,
    gid: int,
) -> None:
    try:
        _drop_identity(uid, gid)
        try:
            Path(private_key_path).read_bytes()
            key_denied = False
        except PermissionError:
            key_denied = True
        try:
            Path(database_path).read_bytes()
            journal_denied = False
        except PermissionError:
            journal_denied = True

        direct_backend_denied = False
        direct = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            direct.connect(backend_socket)
        except PermissionError:
            direct_backend_denied = True
        finally:
            direct.close()

        observer_signal_denied = False
        try:
            os.kill(observer_pid, signal.SIGTERM)
        except PermissionError:
            observer_signal_denied = True

        gateway = RemotePythonToolGateway(
            base_url,
            producer_token=producer_token,
            timeout=5.0,
        )
        result = gateway.invoke(
            "producer-os-call-1",
            "lookup_record",
            {"record_id": "R-OS-17"},
        )
        try:
            request = urllib.request.Request(
                base_url + "/close",
                data=b"{}",
                headers={
                    "Authorization": "Bearer " + producer_token,
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            urllib.request.urlopen(request, timeout=5)
            producer_close_denied = False
        except urllib.error.HTTPError as exc:
            producer_close_denied = exc.code == 401

        _send_line(result_fd, {
            "key_read_denied": key_denied,
            "journal_read_denied": journal_denied,
            "direct_backend_denied": direct_backend_denied,
            "observer_signal_denied": observer_signal_denied,
            "producer_close_denied": producer_close_denied,
            "gateway_result": result,
        })
        os._exit(0)
    except BaseException as exc:
        try:
            _send_line(result_fd, {"error": f"{type(exc).__name__}:{exc}"})
        except OSError:
            pass
        os._exit(1)


@unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0, "requires Linux root to test OS identities")
class ObserverOSIsolationTests(unittest.TestCase):
    def test_producer_can_only_reach_tools_through_separate_observer_identity(self):
        base = Path(tempfile.mkdtemp(prefix="gco-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        active_children: set[int] = set()

        def stop_children() -> None:
            for child_pid in list(active_children):
                try:
                    os.kill(child_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            for child_pid in list(active_children):
                try:
                    os.waitpid(child_pid, 0)
                except ChildProcessError:
                    pass
                active_children.discard(child_pid)

        self.addCleanup(stop_children)
        observer_uid = 62001
        observer_gid = 62001
        producer_uid = 62002
        producer_gid = 62002
        # The observer owns the entire test root; the producer has no
        # directory permissions at all. The privileged test parent can still
        # inspect and clean up the tree.
        os.chown(base, observer_uid, observer_gid)
        os.chmod(base, 0o700)
        private_dir = base / "observer"
        private_dir.mkdir(mode=0o700)
        os.chown(private_dir, observer_uid, observer_gid)

        private_key = Ed25519PrivateKey.generate()
        private_key_pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        public_key_pem = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        key_path = private_dir / "observer-ed25519.pem"
        key_path.write_bytes(private_key_pem)
        os.chown(key_path, observer_uid, observer_gid)
        os.chmod(key_path, 0o600)

        database_path = private_dir / "events.sqlite3"
        backend_socket = str(private_dir / "protected-backend.sock")
        nonce = secrets.token_hex(32)
        producer_token = secrets.token_hex(32)
        controller_token = secrets.token_hex(32)

        port_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        port_socket.bind(("127.0.0.1", 0))
        port = port_socket.getsockname()[1]
        port_socket.close()
        host = "127.0.0.1"
        base_url = f"http://{host}:{port}"

        backend_read, backend_write = os.pipe()
        backend_pid = os.fork()
        if backend_pid == 0:
            os.close(backend_read)
            _backend_process(backend_socket, backend_write, observer_uid, observer_gid)
            os._exit(1)
        active_children.add(backend_pid)
        os.close(backend_write)
        backend_ready = _read_ready(backend_read)
        os.close(backend_read)
        self.assertEqual(backend_ready, b"ready")

        worker_read, worker_write = os.pipe()
        worker_pid = os.fork()
        if worker_pid == 0:
            os.close(worker_read)
            _observer_process(
                private_key_path=str(key_path),
                database_path=str(database_path),
                backend_socket=backend_socket,
                host=host,
                port=port,
                nonce=nonce,
                producer_token=producer_token,
                controller_token=controller_token,
                ready_fd=worker_write,
                uid=observer_uid,
                gid=observer_gid,
            )
            os._exit(1)
        active_children.add(worker_pid)
        os.close(worker_write)
        try:
            worker_ready = _read_ready(worker_read, timeout=10)
        finally:
            os.close(worker_read)
        self.assertEqual(worker_ready, b"ready")

        result_read, result_write = os.pipe()
        producer_pid = os.fork()
        if producer_pid == 0:
            os.close(result_read)
            _producer_process(
                private_key_path=str(key_path),
                database_path=str(database_path),
                backend_socket=backend_socket,
                base_url=base_url,
                producer_token=producer_token,
                observer_pid=worker_pid,
                result_fd=result_write,
                uid=producer_uid,
                gid=producer_gid,
            )
            os._exit(1)
        active_children.add(producer_pid)
        os.close(result_write)

        try:
            producer_result = _read_ready(result_read, timeout=15)
        finally:
            os.close(result_read)
        _, producer_status = os.waitpid(producer_pid, 0)
        active_children.discard(producer_pid)
        self.assertTrue(os.WIFEXITED(producer_status))
        self.assertEqual(os.WEXITSTATUS(producer_status), 0)
        report = json.loads(producer_result.decode("utf-8"))

        self.assertNotIn("error", report, report)
        self.assertTrue(report["key_read_denied"], report)
        self.assertTrue(report["journal_read_denied"], report)
        self.assertTrue(report["direct_backend_denied"], report)
        self.assertTrue(report["observer_signal_denied"], report)
        self.assertTrue(report["producer_close_denied"], report)
        self.assertEqual(
            report["gateway_result"],
            {"record_id": "R-OS-17", "found": True},
        )

        controller = ObserverGatewayController(
            base_url,
            controller_token=controller_token,
            timeout=5.0,
        )
        close_record = controller.close()
        self.assertEqual(close_record["terminal_status"], "complete")

        _, worker_status = os.waitpid(worker_pid, 0)
        active_children.discard(worker_pid)
        self.assertTrue(os.WIFEXITED(worker_status))
        self.assertEqual(os.WEXITSTATUS(worker_status), 0)

        with sqlite3.connect(database_path) as db:
            rows = db.execute(
                "SELECT record_json FROM observer_records WHERE run_id=? ORDER BY seq",
                (_RUN_ID,),
            ).fetchall()
        records = [json.loads(row[0]) for row in rows]
        verified = verify_observer_stream(
            records,
            public_key_pem=public_key_pem,
            expected_run_id=_RUN_ID,
            observer_nonce=nonce,
        )
        self.assertTrue(verified["observer_signature_verified"])
        self.assertTrue(verified["observer_session_complete"])
        self.assertEqual(verified["observed_dispatch_count"], 1)

        db_stat = database_path.stat()
        self.assertEqual(db_stat.st_uid, observer_uid)
        self.assertEqual(stat.S_IMODE(db_stat.st_mode), 0o600)

        os.kill(backend_pid, signal.SIGTERM)
        os.waitpid(backend_pid, 0)
        active_children.discard(backend_pid)


if __name__ == "__main__":
    unittest.main()
