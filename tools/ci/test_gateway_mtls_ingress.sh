#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

TEMP_ROOT="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/ghostcap-mtls-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
GATEWAY_DIR="$TEMP_ROOT/gateway"
INGRESS_DIR="$TEMP_ROOT/ingress"
AGENT_DIR="$TEMP_ROOT/agent"
PROVIDER_DIR="$TEMP_ROOT/provider"
PROVIDER_AGENT_DIR="$AGENT_DIR/provider"
CA_DIR="$TEMP_ROOT/ca-private"
FAKE_UPSTREAM_RECORD="$TEMP_ROOT/fake-provider-record.jsonl"
FAKE_UPSTREAM_LOG="$TEMP_ROOT/fake-provider.log"
mkdir -p "$GATEWAY_DIR" "$INGRESS_DIR" "$AGENT_DIR" "$PROVIDER_DIR" "$PROVIDER_AGENT_DIR" "$CA_DIR"
chmod 700 "$TEMP_ROOT" "$GATEWAY_DIR" "$INGRESS_DIR" "$AGENT_DIR" "$PROVIDER_DIR" "$PROVIDER_AGENT_DIR" "$CA_DIR"

PROJECT="ghostcap-mtls-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
export GHOSTCAP_GATEWAY_IMAGE="${GHOSTCAP_GATEWAY_IMAGE:-ghostcap-gateway-audit:ci}"
export GHOSTCAP_PROVIDER_PROXY_IMAGE="${GHOSTCAP_PROVIDER_PROXY_IMAGE:-ghostcap-provider-api-proxy:ci}"
export NGINX_IMAGE="${NGINX_IMAGE:-nginxinc/nginx-unprivileged:stable-alpine}"
export GHOSTCAP_GATEWAY_BIND_ADDRESS=127.0.0.1
export GHOSTCAP_GATEWAY_INGRESS_PORT=8767
export GHOSTCAP_GATEWAY_SIGNING_KEY_FILE="$GATEWAY_DIR/gateway-ed25519.pem"
export GHOSTCAP_GATEWAY_TOKEN_FILE="$GATEWAY_DIR/client-token"
export GHOSTCAP_GATEWAY_INGRESS_CERT_FILE="$INGRESS_DIR/gateway-ingress.crt"
export GHOSTCAP_GATEWAY_INGRESS_KEY_FILE="$INGRESS_DIR/gateway-ingress.key"
export GHOSTCAP_GATEWAY_CLIENT_CA_FILE="$INGRESS_DIR/client-ca.crt"
export GHOSTCAP_PROVIDER_SIGNING_KEY_FILE="$PROVIDER_DIR/gateway-ed25519.pem"
export GHOSTCAP_PROVIDER_PROXY_TOKEN_FILE="$PROVIDER_DIR/client-token"
export GHOSTCAP_PROVIDER_API_KEY_FILE="$PROVIDER_DIR/provider-api-key"
export GHOSTCAP_PROVIDER_BODY_ENCRYPTION_KEY_FILE="$PROVIDER_DIR/body-encryption-key"
export GHOSTCAP_PROVIDER_UPSTREAM_BASE_URL="http://host.docker.internal:8780"
export GHOSTCAP_PROVIDER_ALLOW_INSECURE_UPSTREAM_FOR_TESTING=1
export GHOSTCAP_PROVIDER_TIMEOUT_SECONDS=10
export COMPOSE_PROJECT_NAME="$PROJECT"
FAKE_UPSTREAM_PID=""
CI_PROVIDER_API_KEY="ghostcap-ci-provider-key-not-real-123456"

cleanup() {
    if [ -n "$FAKE_UPSTREAM_PID" ]; then
        kill "$FAKE_UPSTREAM_PID" >/dev/null 2>&1 || true
        wait "$FAKE_UPSTREAM_PID" >/dev/null 2>&1 || true
    fi
    docker compose -f infra/gateway-audit/compose.mtls.yml down --volumes --remove-orphans >/dev/null 2>&1 || true
    if command -v sudo >/dev/null 2>&1; then
        sudo rm -rf "$TEMP_ROOT"
    else
        rm -rf "$TEMP_ROOT"
    fi
}
trap cleanup EXIT

python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory "$GATEWAY_DIR"
python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory "$PROVIDER_DIR"
printf '%s\n' "$CI_PROVIDER_API_KEY" > "$PROVIDER_DIR/provider-api-key"
python -c 'import secrets,sys; sys.stdout.buffer.write(secrets.token_bytes(32))' > "$PROVIDER_DIR/body-encryption-key"
chmod 600 "$PROVIDER_DIR/provider-api-key" "$PROVIDER_DIR/body-encryption-key"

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
# The OpenAI-compatible agent client receives only the provider-proxy token
# and proxy public-key pin. The real provider key stays in the proxy container.
cp "$PROVIDER_DIR/client-token" "$PROVIDER_AGENT_DIR/proxy-client-token"
cp "$PROVIDER_DIR/gateway-public-key.b64" "$PROVIDER_AGENT_DIR/proxy-public-key.b64"
# CI acts as the evidence custodian; the agent-facing environment never gets
# the body-decryption key in a real deployment.
cp "$PROVIDER_DIR/body-encryption-key" "$PROVIDER_AGENT_DIR/evidence-body-encryption.key"

# Set file modes while the files are still owned by the CI user, then
# transfer each secret directory to the identity that consumes it.
chmod 700 "$GATEWAY_DIR" "$INGRESS_DIR" "$AGENT_DIR" "$PROVIDER_DIR" "$PROVIDER_AGENT_DIR"
chmod 600 "$GATEWAY_DIR/gateway-ed25519.pem" "$GATEWAY_DIR/client-token"
chmod 600 "$PROVIDER_DIR/gateway-ed25519.pem" "$PROVIDER_DIR/client-token" "$PROVIDER_DIR/provider-api-key" "$PROVIDER_DIR/body-encryption-key"
chmod 600 "$PROVIDER_AGENT_DIR/evidence-body-encryption.key"
chmod 600 "$PROVIDER_AGENT_DIR/proxy-client-token"
chmod 644 "$PROVIDER_AGENT_DIR/proxy-public-key.b64"
chmod 600 "$INGRESS_DIR/gateway-ingress.key"
chmod 644 "$INGRESS_DIR/gateway-ingress.crt" "$INGRESS_DIR/client-ca.crt"
chmod 600 "$AGENT_DIR/agent-client.key" "$AGENT_DIR/gateway-client-token"
chmod 644 "$AGENT_DIR/agent-client.crt" "$AGENT_DIR/server-ca.crt" "$AGENT_DIR/gateway-public-key.b64"
if command -v sudo >/dev/null 2>&1; then
    sudo chown -R 10001:10001 "$GATEWAY_DIR"
    sudo chown -R 10002:10002 "$PROVIDER_DIR"
    sudo chown -R 101:101 "$INGRESS_DIR"
else
    chown -R 10001:10001 "$GATEWAY_DIR"
    chown -R 10002:10002 "$PROVIDER_DIR"
    chown -R 101:101 "$INGRESS_DIR"
fi

# Start a provider-compatible fake upstream on the host. The proxy container
# reaches it through host.docker.internal; no real provider key or API spend.
python tools/ci/fake_openai_upstream.py \
  --host 0.0.0.0 --port 8780 \
  --expected-api-key "$CI_PROVIDER_API_KEY" \
  --record-file "$FAKE_UPSTREAM_RECORD" >"$FAKE_UPSTREAM_LOG" 2>&1 &
FAKE_UPSTREAM_PID=$!
for attempt in $(seq 1 60); do
    if python - <<'PY'
import urllib.request
try:
    urllib.request.urlopen("http://127.0.0.1:8780/healthz", timeout=1).read()
except Exception:
    raise SystemExit(1)
PY
    then
        break
    fi
    if [ "$attempt" = "60" ]; then
        cat "$FAKE_UPSTREAM_LOG"
        exit 1
    fi
    sleep 1
done

docker compose -f infra/gateway-audit/compose.mtls.yml config --quiet
docker compose -f infra/gateway-audit/compose.mtls.yml up --detach

export GHOSTCAP_MTLS_SERVER_CA="$AGENT_DIR/server-ca.crt"
export GHOSTCAP_MTLS_CLIENT_CERT="$AGENT_DIR/agent-client.crt"
export GHOSTCAP_MTLS_CLIENT_KEY="$AGENT_DIR/agent-client.key"
export GHOSTCAP_MTLS_GATEWAY_PUBLIC_KEY
GHOSTCAP_MTLS_GATEWAY_PUBLIC_KEY="$(tr -d '\r\n' < "$AGENT_DIR/gateway-public-key.b64")"
export GHOSTCAP_MTLS_TOKEN
GHOSTCAP_MTLS_TOKEN="$(tr -d '\r\n' < "$AGENT_DIR/gateway-client-token")"
export GHOSTCAP_PROVIDER_PROXY_TOKEN
GHOSTCAP_PROVIDER_PROXY_TOKEN="$(tr -d '\r\n' < "$PROVIDER_AGENT_DIR/proxy-client-token")"
export GHOSTCAP_PROVIDER_PROXY_PUBLIC_KEY
GHOSTCAP_PROVIDER_PROXY_PUBLIC_KEY="$(tr -d '\r\n' < "$PROVIDER_AGENT_DIR/proxy-public-key.b64")"
export GHOSTCAP_PROVIDER_API_KEY_CI="$CI_PROVIDER_API_KEY"
export GHOSTCAP_PROVIDER_BODY_ENCRYPTION_KEY_FOR_AUDIT="$PROVIDER_AGENT_DIR/evidence-body-encryption.key"
export GHOSTCAP_FAKE_UPSTREAM_RECORD="$FAKE_UPSTREAM_RECORD"

python - <<'PY'
import base64
import hashlib
import json
import os
import ssl
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ghostcap_v06.gateway_audit_service import (
    GatewayAuditClient,
    GatewayAuditServiceError,
)
from ghostcap_v06.provider_api_proxy import decrypt_provider_body

url = "https://localhost:8767"
server_ca = os.environ["GHOSTCAP_MTLS_SERVER_CA"]
client_cert = os.environ["GHOSTCAP_MTLS_CLIENT_CERT"]
client_key = os.environ["GHOSTCAP_MTLS_CLIENT_KEY"]
public_key = os.environ["GHOSTCAP_MTLS_GATEWAY_PUBLIC_KEY"]
token = os.environ["GHOSTCAP_MTLS_TOKEN"]
provider_proxy_token = os.environ["GHOSTCAP_PROVIDER_PROXY_TOKEN"]
provider_proxy_public_key = os.environ["GHOSTCAP_PROVIDER_PROXY_PUBLIC_KEY"]
provider_api_key = os.environ["GHOSTCAP_PROVIDER_API_KEY_CI"]
fake_upstream_record = os.environ["GHOSTCAP_FAKE_UPSTREAM_RECORD"]
body_encryption_key = open(
    os.environ["GHOSTCAP_PROVIDER_BODY_ENCRYPTION_KEY_FOR_AUDIT"], "rb"
).read()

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

# The API client below does not import or invoke the Agents SDK adapter.
# The independent proxy, not the agent observer, must capture the provider HTTP
# entity body and response, inject the provider key, and durably sign both events.
provider_run_id = "ghostcap-provider-proxy-ci"
provider_nonce = os.urandom(32).hex()
provider_body = b'{"model":"ci-model","input":"exact provider-bound test prompt"}'
provider_request = Request(
    url + "/v1/responses",
    data=provider_body,
    method="POST",
    headers={
        "Authorization": "Bearer " + provider_proxy_token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-GHOSTCAP-Run-ID": provider_run_id,
        "X-GHOSTCAP-Run-Nonce": provider_nonce,
    },
)
with urlopen(provider_request, context=health_context, timeout=15) as response:
    provider_status = response.status
    provider_response_body = response.read()
assert provider_status == 200
assert json.loads(provider_response_body)["output_text"] == "captured-from-fake-provider"

provider_audit = GatewayAuditClient(
    base_url=url + "/__ghostcap/provider-audit",
    bearer_token=provider_proxy_token,
    trusted_public_key_b64=provider_proxy_public_key,
    ca_bundle_file=server_ca,
    client_certificate_file=client_cert,
    client_private_key_file=client_key,
    timeout_seconds=5,
)
provider_events = provider_audit.load_events(provider_run_id)
provider_checkpoint = provider_audit.latest_checkpoint(provider_run_id)
assert [item["event_type"] for item in provider_events] == [
    "provider_http_request", "provider_http_response"
]
request_payload = provider_events[0]["payload"]
response_payload = provider_events[1]["payload"]
assert decrypt_provider_body(
    request_payload, run_id=provider_run_id, direction="request",
    encryption_key=body_encryption_key,
) == provider_body
assert request_payload["body_sha256"] == hashlib.sha256(provider_body).hexdigest()
assert request_payload["capture_boundary"].startswith("independent provider egress proxy")
assert request_payload["provider_credential"].startswith("injected from proxy-only secret")
assert "Authorization" in request_payload["upstream_request_headers"]
assert provider_events[1]["payload"]["request_event_hash"] == provider_events[0]["event_hash"]
assert decrypt_provider_body(
    response_payload, run_id=provider_run_id, direction="response",
    encryption_key=body_encryption_key,
) == provider_response_body
assert response_payload["body_sha256"] == hashlib.sha256(provider_response_body).hexdigest()
assert response_payload["provider_http_status"] == 200
assert provider_body.decode("utf-8") not in repr(provider_events)
assert provider_response_body.decode("utf-8") not in repr(provider_events)
assert provider_checkpoint["sequence"] == 2
assert provider_api_key not in repr(provider_events)
assert provider_proxy_token not in repr(provider_events)

# Verify the fake upstream actually received the server-side provider API key,
# not the agent's proxy token, and got the exact original request body.
with open(fake_upstream_record, "r", encoding="utf-8") as stream:
    upstream_records = [json.loads(line) for line in stream if line.strip()]
assert len(upstream_records) == 1
assert upstream_records[0]["authorization_valid"] is True
assert upstream_records[0]["path"] == "/v1/responses"
assert base64.b64decode(upstream_records[0]["body_b64"]) == provider_body

# The proxy rejects invalid client tokens and streaming mode before upstream.
bad_provider_request = Request(
    url + "/v1/responses",
    data=provider_body,
    method="POST",
    headers={
        "Authorization": "Bearer " + ("invalid-" * 6),
        "Content-Type": "application/json",
        "X-GHOSTCAP-Run-ID": provider_run_id,
        "X-GHOSTCAP-Run-Nonce": provider_nonce,
    },
)
try:
    urlopen(bad_provider_request, context=health_context, timeout=5)
    raise AssertionError("provider proxy accepted an invalid client token")
except HTTPError as exc:
    assert exc.code == 401

stream_body = b'{"model":"ci-model","input":"stream must be denied","stream":true}'
stream_request = Request(
    url + "/v1/responses",
    data=stream_body,
    method="POST",
    headers={
        "Authorization": "Bearer " + provider_proxy_token,
        "Content-Type": "application/json",
        "X-GHOSTCAP-Run-ID": provider_run_id,
        "X-GHOSTCAP-Run-Nonce": provider_nonce,
    },
)
try:
    urlopen(stream_request, context=health_context, timeout=5)
    raise AssertionError("provider proxy accepted a streaming request without streaming capture")
except HTTPError as exc:
    assert exc.code == 400
    assert json.loads(exc.read())["error"]["code"] == "streaming_not_supported"

with open(fake_upstream_record, "r", encoding="utf-8") as stream:
    assert sum(1 for line in stream if line.strip()) == 1

provider_proxy_container = subprocess.check_output(
    ["docker", "compose", "-f", "infra/gateway-audit/compose.mtls.yml", "ps", "-q", "provider-api-proxy"],
    text=True,
).strip()
assert provider_proxy_container, "provider proxy container is missing"
provider_published = subprocess.check_output(["docker", "port", provider_proxy_container], text=True).strip()
assert not provider_published, f"provider proxy unexpectedly publishes a host port: {provider_published!r}"

print("GHOSTCAP_PROVIDER_PROXY_CAPTURED_EXACT_REQUEST")
print("GHOSTCAP_PROVIDER_PROXY_CAPTURED_EXACT_RESPONSE")
print("GHOSTCAP_PROVIDER_PROXY_INJECTED_SERVER_SIDE_PROVIDER_KEY")
print("GHOSTCAP_PROVIDER_PROXY_SIGNED_AND_CHECKPOINTED")
print("GHOSTCAP_PROVIDER_PROXY_AUTH_REQUIRED")
print("GHOSTCAP_PROVIDER_PROXY_STREAMING_FAIL_CLOSED")
print("GHOSTCAP_PROVIDER_PROXY_HAS_NO_PUBLISHED_HOST_PORT")

print("GHOSTCAP_MTLS_INGRESS_OK")
print("GHOSTCAP_MTLS_CLIENT_CERTIFICATE_REQUIRED")
print("GHOSTCAP_MTLS_BEARER_AUTH_REQUIRED")
print("GHOSTCAP_MTLS_SIGNED_EVENT_AND_CHECKPOINT_OK")
print("GHOSTCAP_MTLS_SIGNER_HAS_NO_PUBLISHED_HOST_PORT")
PY
