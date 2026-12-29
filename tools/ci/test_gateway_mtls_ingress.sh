#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

TEMP_ROOT="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/ghostcap-mtls-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
GATEWAY_DIR="$TEMP_ROOT/gateway"
INGRESS_DIR="$TEMP_ROOT/ingress"
AGENT_DIR="$TEMP_ROOT/agent"
CA_DIR="$TEMP_ROOT/ca-private"
mkdir -p "$GATEWAY_DIR" "$INGRESS_DIR" "$AGENT_DIR" "$CA_DIR"
chmod 700 "$TEMP_ROOT" "$GATEWAY_DIR" "$INGRESS_DIR" "$AGENT_DIR" "$CA_DIR"

PROJECT="ghostcap-mtls-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
export GHOSTCAP_GATEWAY_IMAGE="${GHOSTCAP_GATEWAY_IMAGE:-ghostcap-gateway-audit:ci}"
export NGINX_IMAGE="${NGINX_IMAGE:-nginxinc/nginx-unprivileged:stable-alpine}"
export GHOSTCAP_GATEWAY_BIND_ADDRESS=127.0.0.1
export GHOSTCAP_GATEWAY_INGRESS_PORT=8767
export GHOSTCAP_GATEWAY_SIGNING_KEY_FILE="$GATEWAY_DIR/gateway-ed25519.pem"
export GHOSTCAP_GATEWAY_TOKEN_FILE="$GATEWAY_DIR/client-token"
export GHOSTCAP_GATEWAY_INGRESS_CERT_FILE="$INGRESS_DIR/gateway-ingress.crt"
export GHOSTCAP_GATEWAY_INGRESS_KEY_FILE="$INGRESS_DIR/gateway-ingress.key"
export GHOSTCAP_GATEWAY_CLIENT_CA_FILE="$INGRESS_DIR/client-ca.crt"
export COMPOSE_PROJECT_NAME="$PROJECT"

cleanup() {
    docker compose -f infra/gateway-audit/compose.mtls.yml down --volumes --remove-orphans >/dev/null 2>&1 || true
    if command -v sudo >/dev/null 2>&1; then
        sudo rm -rf "$TEMP_ROOT"
    else
        rm -rf "$TEMP_ROOT"
    fi
}
trap cleanup EXIT

python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory "$GATEWAY_DIR"

# Use distinct issuing CAs for the ingress server identity and agent client identity.
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 2 \
  -keyout "$CA_DIR/server-ca.key" -out "$AGENT_DIR/server-ca.crt" \
  -subj "/CN=GHOSTCAP CI ingress server CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "subjectKeyIdentifier=hash"
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 2 \
  -keyout "$CA_DIR/client-ca.key" -out "$INGRESS_DIR/client-ca.crt" \
  -subj "/CN=GHOSTCAP CI agent client CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "subjectKeyIdentifier=hash"

openssl req -new -newkey rsa:2048 -nodes -sha256 \
  -keyout "$INGRESS_DIR/gateway-ingress.key" \
  -out "$CA_DIR/gateway-ingress.csr" -subj "/CN=localhost"
cat > "$CA_DIR/server.ext" <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,IP:127.0.0.1
EOF
openssl x509 -req -sha256 -days 1 \
  -in "$CA_DIR/gateway-ingress.csr" \
  -CA "$AGENT_DIR/server-ca.crt" -CAkey "$CA_DIR/server-ca.key" -CAcreateserial \
  -extfile "$CA_DIR/server.ext" -out "$INGRESS_DIR/gateway-ingress.crt"

openssl req -new -newkey rsa:2048 -nodes -sha256 \
  -keyout "$AGENT_DIR/agent-client.key" \
  -out "$CA_DIR/agent-client.csr" -subj "/CN=ghostcap-ci-agent"
cat > "$CA_DIR/client.ext" <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
EOF
openssl x509 -req -sha256 -days 1 \
  -in "$CA_DIR/agent-client.csr" \
  -CA "$INGRESS_DIR/client-ca.crt" -CAkey "$CA_DIR/client-ca.key" -CAcreateserial \
  -extfile "$CA_DIR/client.ext" -out "$AGENT_DIR/agent-client.crt"

# The host-side agent test needs only its bearer token and the public key pin.
# Copy those non-signing materials out before locking the signer directory to
# UID 10001; never copy the gateway private signing key.
cp "$GATEWAY_DIR/client-token" "$AGENT_DIR/gateway-client-token"
cp "$GATEWAY_DIR/gateway-public-key.b64" "$AGENT_DIR/gateway-public-key.b64"

# Set file modes while the files are still owned by the CI user, then
# transfer each secret directory to the identity that consumes it.
chmod 700 "$GATEWAY_DIR" "$INGRESS_DIR" "$AGENT_DIR"
chmod 600 "$GATEWAY_DIR/gateway-ed25519.pem" "$GATEWAY_DIR/client-token"
chmod 600 "$INGRESS_DIR/gateway-ingress.key"
chmod 644 "$INGRESS_DIR/gateway-ingress.crt" "$INGRESS_DIR/client-ca.crt"
chmod 600 "$AGENT_DIR/agent-client.key" "$AGENT_DIR/gateway-client-token"
chmod 644 "$AGENT_DIR/agent-client.crt" "$AGENT_DIR/server-ca.crt" "$AGENT_DIR/gateway-public-key.b64"
if command -v sudo >/dev/null 2>&1; then
    sudo chown -R 10001:10001 "$GATEWAY_DIR"
    sudo chown -R 101:101 "$INGRESS_DIR"
else
    chown -R 10001:10001 "$GATEWAY_DIR"
    chown -R 101:101 "$INGRESS_DIR"
fi

docker compose -f infra/gateway-audit/compose.mtls.yml config --quiet
docker compose -f infra/gateway-audit/compose.mtls.yml up --detach

export GHOSTCAP_MTLS_SERVER_CA="$AGENT_DIR/server-ca.crt"
export GHOSTCAP_MTLS_CLIENT_CERT="$AGENT_DIR/agent-client.crt"
export GHOSTCAP_MTLS_CLIENT_KEY="$AGENT_DIR/agent-client.key"
export GHOSTCAP_MTLS_GATEWAY_PUBLIC_KEY
GHOSTCAP_MTLS_GATEWAY_PUBLIC_KEY="$(tr -d '\r\n' < "$AGENT_DIR/gateway-public-key.b64")"
export GHOSTCAP_MTLS_TOKEN
GHOSTCAP_MTLS_TOKEN="$(tr -d '\r\n' < "$AGENT_DIR/gateway-client-token")"

python - <<'PY'
import os
import ssl
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from ghostcap_v06.gateway_audit_service import (
    GatewayAuditClient,
    GatewayAuditServiceError,
)

url = "https://localhost:8767"
server_ca = os.environ["GHOSTCAP_MTLS_SERVER_CA"]
client_cert = os.environ["GHOSTCAP_MTLS_CLIENT_CERT"]
client_key = os.environ["GHOSTCAP_MTLS_CLIENT_KEY"]
public_key = os.environ["GHOSTCAP_MTLS_GATEWAY_PUBLIC_KEY"]
token = os.environ["GHOSTCAP_MTLS_TOKEN"]

client = GatewayAuditClient(
    base_url=url,
    bearer_token=token,
    trusted_public_key_b64=public_key,
    ca_bundle_file=server_ca,
    client_certificate_file=client_cert,
    client_private_key_file=client_key,
    timeout_seconds=5,
)

# Wait until the TLS ingress is serving with its client-auth policy.
health_context = ssl.create_default_context(cafile=server_ca)
health_context.load_cert_chain(certfile=client_cert, keyfile=client_key)
for attempt in range(60):
    try:
        with urlopen(url + "/healthz", context=health_context, timeout=2) as response:
            if response.status == 200:
                break
    except Exception:
        if attempt == 59:
            raise
        time.sleep(1)
else:
    raise SystemExit("mTLS ingress did not become healthy")

# A real signed append/read/checkpoint round trip must traverse the mTLS proxy.
run_id = "ghostcap-mtls-ci-smoke"
nonce = os.urandom(32).hex()
event = client.append_event({
    "sequence": 1,
    "event_type": "model_request",
    "run_id": run_id,
    "run_nonce": nonce,
    "payload": {"probe": "mutual-tls-ingress"},
    "previous_hash": "0" * 64,
})
events = client.load_events(run_id)
checkpoint = client.latest_checkpoint(run_id)
assert len(events) == 1 and events[0] == event
assert checkpoint["sequence"] == 1

# The TLS listener must reject callers that trust the server CA but present no
# client certificate. mTLS is required even for the health endpoint.
server_only_context = ssl.create_default_context(cafile=server_ca)
try:
    with urlopen(url + "/healthz", context=server_only_context, timeout=5):
        raise AssertionError("mTLS ingress accepted a client without a certificate")
except ssl.SSLError:
    pass
except HTTPError as exc:
    body = exc.read().decode("utf-8", errors="replace")
    if exc.code != 400 or "No required SSL certificate" not in body:
        raise AssertionError(
            f"unexpected response to certificate-less request: HTTP {exc.code}: {body}"
        ) from exc
except URLError as exc:
    if not isinstance(exc.reason, ssl.SSLError):
        raise

# A valid client certificate is not a substitute for the application bearer
# credential; both controls must be satisfied.
bad_token_client = GatewayAuditClient(
    base_url=url,
    bearer_token="invalid-" + ("x" * 48),
    trusted_public_key_b64=public_key,
    ca_bundle_file=server_ca,
    client_certificate_file=client_cert,
    client_private_key_file=client_key,
    timeout_seconds=5,
)
try:
    bad_token_client.load_events(run_id)
    raise AssertionError("gateway accepted an invalid bearer token")
except GatewayAuditServiceError as exc:
    assert "401" in str(exc)

# The signer service must not publish a direct host port; only nginx is exposed.
container_id = subprocess.check_output(
    ["docker", "compose", "-f", "infra/gateway-audit/compose.mtls.yml", "ps", "-q", "gateway-audit"],
    text=True,
).strip()
assert container_id, "gateway signer container is missing"
published = subprocess.check_output(["docker", "port", container_id], text=True).strip()
assert not published, f"gateway signer unexpectedly publishes a host port: {published!r}"

print("GHOSTCAP_MTLS_INGRESS_OK")
print("GHOSTCAP_MTLS_CLIENT_CERTIFICATE_REQUIRED")
print("GHOSTCAP_MTLS_BEARER_AUTH_REQUIRED")
print("GHOSTCAP_MTLS_SIGNED_EVENT_AND_CHECKPOINT_OK")
print("GHOSTCAP_MTLS_SIGNER_HAS_NO_PUBLISHED_HOST_PORT")
PY
