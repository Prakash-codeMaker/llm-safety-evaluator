# GHOSTCAP observer deployment with OS isolation

This deployment profile moves the observer signing key, observer journal and
protected tool implementations into a dedicated Linux service account. The
agent/producer process runs under a different OS identity and receives only
the producer-scoped gateway token.

The intended access graph is:

```text
                         loopback HTTP + producer token
  ghostcap-producer  --------------------------------------+
        |                                                  |
        | direct connect denied by Unix socket ACL          v
        X                                           ghostcap-observer
        |                                           - observer worker
        X                                           - Ed25519 private key
        |                                           - observer journal
        +---- cannot read key or journal             |
                                                    | Unix domain socket
                                                    | permitted to observer
                                                    v
                                             protected tool backend

  trusted run controller -- controller token --> POST /close
```

This is a Linux deployment recipe and an executable CI-tested boundary. It
does not claim to defend against root, kernel compromise, a malicious observer
administrator, or a producer that is granted access to the protected tool
backend through another credential or network path.

## 1. Create separate identities and directories

Use distinct non-login service users. Do not add the producer to the observer
or protected-backend groups.

```bash
sudo groupadd --system ghostcap-observer
sudo useradd --system --gid ghostcap-observer --home-dir /nonexistent \
  --shell /usr/sbin/nologin ghostcap-observer

# Use an existing application service account where possible. Otherwise:
sudo useradd --system --home-dir /nonexistent \
  --shell /usr/sbin/nologin ghostcap-producer

sudo install -d -o root -g ghostcap-observer -m 0750 /etc/ghostcap-observer
sudo install -d -o root -g root -m 0755 /opt/ghostcap-observer
sudo install -d -o ghostcap-observer -g ghostcap-observer -m 0700 \
  /var/lib/ghostcap-observer
```

Install the application in a dedicated, root-owned virtual environment that
the producer cannot modify:

```bash
sudo python3 -m venv /opt/ghostcap-observer/venv
sudo /opt/ghostcap-observer/venv/bin/pip install \
  "ghostcap-eval[observer-gateway]"
sudo chown -R root:root /opt/ghostcap-observer
sudo chmod -R go-w /opt/ghostcap-observer
```

Deploy the protected tool module in that environment or in another
root-owned read-only location. Never load executable tool code from a
producer-writable directory.

## 2. Provision signing material

Generate an Ed25519 private key as an operator action:

```bash
sudo openssl genpkey -algorithm ED25519 \
  -out /etc/ghostcap-observer/observer-ed25519.pem
sudo chown ghostcap-observer:ghostcap-observer \
  /etc/ghostcap-observer/observer-ed25519.pem
sudo chmod 0600 /etc/ghostcap-observer/observer-ed25519.pem
```

The worker opens the key with a no-follow file descriptor, then checks
the opened file's type, owner and mode before reading it. Reads are bounded to
64 KiB; the config is likewise opened without following a final-component
symlink, checked through its descriptor, and bounded to 1 MiB. This avoids a
check-then-open race on the final path component. Back up the key through an
approved secret management process; do not add it to Git, application images,
or the producer's filesystem.

Create the worker configuration from the example:

```bash
sudo install -o root -g ghostcap-observer -m 0640 \
  deploy/systemd/worker.json.example /etc/ghostcap-observer/worker.json
sudoedit /etc/ghostcap-observer/worker.json
```

Configure the exact dotted import paths of the protected functions. The
configuration must be admin-managed and not writable by the producer. The
worker entry point validates its exact schema, rejects duplicate JSON keys,
loads functions only inside the worker process, and binds only to loopback.

## 3. Provision separate credentials

Generate independent high-entropy values for the producer token, controller
token, per-run nonce and run ID. For example:

```bash
openssl rand -hex 32
```

Do not reuse the producer token as the controller token. The worker's
root-managed environment file contains the two tokens and the controller's
per-run challenge:

```text
GHOSTCAP_RUN_ID=run-2026-12-25-example
GHOSTCAP_OBSERVER_NONCE=<unique-random-value-at-least-32-characters>
GHOSTCAP_OBSERVER_PRODUCER_TOKEN=<independent-random-producer-token>
GHOSTCAP_OBSERVER_CONTROLLER_TOKEN=<different-random-controller-token>
```

Install it as root-owned and readable only by the observer service group:

```bash
sudo install -o root -g ghostcap-observer -m 0640 /dev/null \
  /etc/ghostcap-observer/worker.env
sudoedit /etc/ghostcap-observer/worker.env
```

The producer service must receive only the producer token in its own
root-managed environment file (for example
`/etc/ghostcap-producer/observer.env`, owner `root:ghostcap-producer`,
mode `0640`). The producer must never receive the controller token, private
key, journal path, worker config path or backend credentials. The trusted
controller receives only the controller token. Rotate/revoke both tokens at
the end of each run.

## 4. Put protected tools behind an observer-only backend boundary

Prefer Unix domain sockets for local protected backends. A typical protected
backend socket directory can be:

- owner: `root`
- group: `ghostcap-observer`
- mode: `0710`

The backend socket should be owned by its service account, group
`ghostcap-observer`, and mode `0660`. The producer must not be a member of
that group and must not have traversal permission on the socket directory.
The worker account can connect; the producer receives an OS-level
`PermissionError` before any backend request reaches the service.

For a remote protected backend, apply host/network firewall rules or
network-policy identity enforcement so only the observer identity/host can
reach it. A loopback HTTP port is not by itself a security boundary between
processes on the same host. Do not expose a second copy of the tool credentials
or backend URL to the producer.

The systemd unit applies `IPAddressDeny=any` and allows loopback only. The
sample is intended for tools using local Unix sockets. If a tool requires
outbound TCP, replace the broad restriction with an explicit, reviewed
allowlist for that backend; do not remove egress controls without an
equivalent enforcement layer.

## 5. Install and start the worker

```bash
sudo install -o root -g root -m 0644 \
  deploy/systemd/ghostcap-observer-worker.service \
  /etc/systemd/system/ghostcap-observer-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now ghostcap-observer-worker.service
sudo systemctl status ghostcap-observer-worker.service
```

The worker process runs as `ghostcap-observer`, with a private state directory,
restricted capabilities, no-new-privileges, a read-only system view, and
loopback-only IP access. The worker starts one observer session from fresh
controller-issued run ID and nonce values. On controller `POST /close`, the
session is signed and the worker HTTP server shuts down. Automatic restart is
disabled deliberately: a closed or crashed run ID cannot be reopened. After a
crash, retain the incomplete evidence, investigate it, and provision a new run
ID and nonce before starting a new session. A forced crash or ungraceful kill
leaves no signed complete close; verifiers must treat the session as
incomplete.

The producer uses only:

```python
from ghostcap_v06 import RemotePythonToolGateway

gateway = RemotePythonToolGateway(
    "http://127.0.0.1:8765",
    producer_token=producer_token,
)
result = gateway.invoke(
    "producer-call-1",
    "lookup_record",
    {"record_id": "R-17"},
)
```

The trusted controller separately uses:

```python
from ghostcap_v06 import ObserverGatewayController

controller = ObserverGatewayController(
    "http://127.0.0.1:8765",
    controller_token=controller_token,
)
close_record = controller.close()
```

## 6. Verify effective OS policy

Before production use, verify the effective identity, key and database modes,
and network/backend restrictions. For example:

```bash
systemctl show ghostcap-observer-worker.service \
  -p User -p Group -p NoNewPrivileges -p ProtectSystem \
  -p ProtectHome -p IPAddressDeny -p IPAddressAllow

sudo stat -c '%U:%G %a %n' \
  /etc/ghostcap-observer/observer-ed25519.pem \
  /var/lib/ghostcap-observer

sudo -u ghostcap-producer test ! -r \
  /etc/ghostcap-observer/observer-ed25519.pem
```

Also test the real production tool backend from the producer service identity.
A denial against the test fixture does not prove that every production backend,
alternate port, cloud credential or second network route is protected.

## 7. Automated enforcement test

`tests/test_ghostcap_observer_os_isolation.py` is a Linux root-only integration
test run by `.github/workflows/observer-os-isolation.yml`. It forks separate
numeric OS identities for the protected backend, observer and producer. It
asserts that:

1. The producer can call an allowed tool through the observer gateway.
2. The producer cannot read the observer private key.
3. The producer cannot connect directly to the protected backend Unix socket.
4. The producer cannot signal the observer process.
5. The producer token cannot close the observer session.
6. The trusted controller can close the run and the resulting observer stream
   verifies with the pinned Ed25519 public key.

The regular cross-version Python unit tests skip this root-only test when not
run as root; the dedicated CI job runs it with `sudo`. This proves the tested
Linux UID, filesystem and Unix-socket boundary. Operators must still replicate
and verify the same controls for their own real tool backends and hosts.
