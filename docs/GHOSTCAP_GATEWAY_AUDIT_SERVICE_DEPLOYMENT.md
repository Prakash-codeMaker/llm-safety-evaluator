# GHOSTCAP remote signer and independent provider API boundary

This reference deployment has three distinct services:

1. gateway-audit signs SDK-side capture events in its own Ed25519 chain.
2. provider-api-proxy owns the actual provider API credential and independently
   observes HTTP request/response entity bodies before they cross the provider
   boundary. It uses a different Ed25519 key and a different SQLite journal.
3. gateway-ingress terminates mTLS for both clients and routes the SDK audit
   API and the model API to their respective services.

The agent process receives only workload credentials for the ingress and
provider proxy. It does not receive either signing private key, the provider
API key, or the provider-body encryption key.

## Provisioning

Create separate signer credentials. Do not reuse the SDK gateway signing key
for the provider proxy:

~~~bash
python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory ./private-gateway-secrets
python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory ./private-provider-proxy-secrets
~~~

The helper creates an Ed25519 private key, a random client token and a public
key pin. It refuses to overwrite existing files. For the provider proxy, also
create two additional files:

~~~bash
# In production, create this file using the approved secret manager.
printf '%s\n' "$OPENAI_API_KEY" > ./private-provider-proxy-secrets/provider-api-key
chmod 600 ./private-provider-proxy-secrets/provider-api-key

# Dedicated 32-byte AES-256-GCM key, separate from the Ed25519 signing key.
openssl rand 32 > ./private-provider-proxy-secrets/body-encryption-key
chmod 600 ./private-provider-proxy-secrets/body-encryption-key
~~~

The provider proxy secret directory and its signing key, client token,
provider API key, and body-encryption key must be readable only by UID/GID
10002. Preserve mode 0700 on the directory and 0600 on all secret files.
The gateway signer uses UID/GID 10001. The Nginx ingress uses UID/GID 101.
Provision their secret directories and files for those identities as well.
Use a managed secret store or KMS/HSM-backed workload identity for production;
do not commit secrets or bake them into container images.

The body-encryption key is an auditor-controlled decryption secret. It must
not be mounted into the agent container or copied to the SDK runtime. Retain
it in a separate secret manager with access logging and recovery procedures.

## Remote Compose deployment

Build both services:

~~~bash
docker build --file infra/gateway-audit/Dockerfile --tag ghostcap-gateway-audit:local .
docker build --file infra/provider-api-proxy/Dockerfile --tag ghostcap-provider-api-proxy:local .
~~~

Configure the service secret paths, upstream origin, and an approved,
immutable Nginx image reference:

~~~bash
export GHOSTCAP_GATEWAY_SIGNING_KEY_FILE=/absolute/path/private-gateway-secrets/gateway-ed25519.pem
export GHOSTCAP_GATEWAY_TOKEN_FILE=/absolute/path/private-gateway-secrets/client-token
export GHOSTCAP_PROVIDER_SIGNING_KEY_FILE=/absolute/path/private-provider-proxy-secrets/gateway-ed25519.pem
export GHOSTCAP_PROVIDER_PROXY_TOKEN_FILE=/absolute/path/private-provider-proxy-secrets/client-token
export GHOSTCAP_PROVIDER_API_KEY_FILE=/absolute/path/private-provider-proxy-secrets/provider-api-key
export GHOSTCAP_PROVIDER_BODY_ENCRYPTION_KEY_FILE=/absolute/path/private-provider-proxy-secrets/body-encryption-key
export GHOSTCAP_PROVIDER_UPSTREAM_BASE_URL=https://api.openai.com
export GHOSTCAP_GATEWAY_INGRESS_CERT_FILE=/absolute/path/ingress-secrets/gateway-ingress.crt
export GHOSTCAP_GATEWAY_INGRESS_KEY_FILE=/absolute/path/ingress-secrets/gateway-ingress.key
export GHOSTCAP_GATEWAY_CLIENT_CA_FILE=/absolute/path/ingress-secrets/client-ca.crt
export NGINX_IMAGE='nginxinc/nginx-unprivileged@sha256:[approved-image-digest]'
export GHOSTCAP_GATEWAY_BIND_ADDRESS=127.0.0.1
export GHOSTCAP_GATEWAY_INGRESS_PORT=8443

docker compose -f infra/gateway-audit/compose.mtls.yml up -d
docker compose -f infra/gateway-audit/compose.mtls.yml ps
~~~

The signer and provider proxy have no published host ports. The ingress is
the only published endpoint and requires a client certificate issued by the
configured client CA. After the mTLS handshake, the provider proxy also
requires its own bearer token. The real provider API key is injected by the
proxy and is never accepted from the agent as an upstream credential.

The Compose networks have different purposes:

- agent-facing is internal-only. Agent containers attached only to that
  network can reach the ingress but cannot route directly to a public model
  provider.
- gateway-private is internal-only and connects the ingress to the two
  evidence services.
- provider-egress is attached only to the provider proxy and permits its
  configured upstream connection.

Compose network separation alone is not a complete egress firewall. In
production, enforce a host/cloud network policy that permits the provider
proxy to reach only the configured upstream provider endpoint and prevents
agent hosts from reaching provider APIs directly. For agents running outside
this Compose deployment, their host/network policy must deny direct provider
egress and allow only the mTLS ingress. Without that enforcement, a
compromised agent could bypass the proxy and its provider requests would not
be observed.

## What the independent provider proxy captures

The proxy accepts only non-streaming JSON POST calls to /v1/responses and
/v1/chat/completions. It does not accept a client-selected upstream host,
path, query, redirect target or provider key. It disables automatic redirects
so its server-held provider credential cannot be sent to a second host. It
rejects stream=true, chunked request bodies and requests larger than the
configured capture limit. WebSocket Responses, streaming, embeddings, file
uploads and other endpoints are not supported in this increment; they fail
closed instead of silently escaping observation.

For each accepted request, the proxy:

1. Authenticates the workload token and requires a run ID plus run nonce.
2. Captures the HTTP request entity body and outbound route/header projection
   after injecting the proxy-held provider credential.
3. Encrypts the body with AES-256-GCM and durably signs the request event
   before making the upstream request.
4. Sends the request to the fixed HTTPS upstream using normal certificate
   validation.
5. Captures and encrypts the upstream response body, status and selected
   response headers; durably signs it before returning any response bytes
   to the agent.
6. Records a signed error event when an upstream request fails.

The signed provider event types are provider_http_request,
provider_http_response, and provider_http_error. They are stored in an
independent journal with a separate Ed25519 chain and signed recovery
checkpoint. The event includes body ciphertext, nonce, plaintext byte length,
SHA-256 digest, provider origin/path, timestamp and correlation to the paired
request event. The AES-GCM associated data binds the ciphertext to the run ID,
capture ID and request/response direction.

The journal does not retain prompt or completion bodies in plaintext. An
authorized auditor can fetch the signed event history, decrypt a body using
the separately held body-encryption key, and verify the plaintext SHA-256.
Protect the journal volume and encryption key with disk encryption, retention
policy, backup and access controls; this Compose reference does not provide
WORM storage or independent organizational custody by itself.

## Configure the OpenAI Agents SDK to use the proxy

Create one run-scoped client with a unique run ID and nonce. The api_key
passed to the OpenAI client is the provider-proxy workload token, not the
real provider API key. Supply the mTLS client certificate and the ingress CA
bundle to the HTTP client:

~~~python
import secrets
import ssl
import uuid

from openai import AsyncOpenAI, DefaultAsyncHttpx2Client
from agents import set_default_openai_client, set_tracing_disabled

tls_context = ssl.create_default_context(cafile="/run/secrets/gateway-server-ca.crt")
tls_context.load_cert_chain(
    certfile="/run/secrets/agent-client.crt",
    keyfile="/run/secrets/agent-client.key",
)
transport = DefaultAsyncHttpx2Client(verify=tls_context, timeout=90.0)

run_id = "gcap-" + uuid.uuid4().hex
run_nonce = secrets.token_hex(32)
openai_client = AsyncOpenAI(
    base_url="https://gateway.example.internal:8443/v1",
    api_key=PROVIDER_PROXY_TOKEN,
    http_client=transport,
    default_headers={
        "X-GHOSTCAP-Run-ID": run_id,
        "X-GHOSTCAP-Run-Nonce": run_nonce,
    },
)
set_default_openai_client(openai_client, use_for_tracing=False)
set_tracing_disabled(True)
~~~

The Agents SDK default OpenAI provider uses the Responses API; Chat
Completions can be selected explicitly. Both supported HTTP endpoints are
routed through the same independent provider proxy. The SDK model request and
response capture remains useful for higher-level semantic evidence, but the
provider proxy is the independent HTTP application-boundary witness. The
repository pins OpenAI Agents SDK 0.30.0, whose OpenAI client uses the HTTPX2
transport family; the example therefore uses DefaultAsyncHttpx2Client rather
than a legacy httpx.AsyncClient. See the
[Agents SDK configuration guide](https://openai.github.io/openai-agents-python/config/)
and [OpenAI HTTPX2 migration guide](https://github.com/openai/openai-python/blob/main/httpx2.md)
for the current client setup and tracing controls.

To retrieve and verify the independent provider event chain, use a
GatewayAuditClient pointed at the namespaced audit route, with the provider
proxy's public key pin and proxy token:

~~~python
provider_audit = GatewayAuditClient(
    base_url="https://gateway.example.internal:8443/__ghostcap/provider-audit",
    bearer_token=PROVIDER_PROXY_TOKEN,
    trusted_public_key_b64=PROVIDER_PROXY_PUBLIC_KEY_B64,
    ca_bundle_file="/run/secrets/gateway-server-ca.crt",
    client_certificate_file="/run/secrets/agent-client.crt",
    client_private_key_file="/run/secrets/agent-client.key",
)
provider_events = provider_audit.load_events(run_id)
provider_checkpoint = provider_audit.latest_checkpoint(run_id)
~~~

The decryption key is supplied only to an authorized evidence-review process,
not to the agent. The separate SDK gateway audit chain continues to be
available at the default /v1/runs/{run_id} route and uses its own public key.

## CI proof

The CI test uses a deterministic fake OpenAI-compatible upstream and a
throwaway provider API key. It does not contact a live provider or incur model
charges. It sends a request through the mTLS ingress without importing or
invoking the GHOSTCAP Agents SDK adapter, then verifies that:

- the fake upstream received the exact request body and the server-side test
  provider key, not the agent's proxy token;
- a separate provider signer durably recorded the request before forwarding;
- a separate signed event captures the exact fake provider response before
  it is returned;
- the request and response ciphertexts decrypt to the exact test bytes and
  match their signed plaintext SHA-256 digests;
- the provider proxy rejects an invalid workload token and rejects streaming
  mode before any upstream call;
- the provider proxy and SDK signer containers have no published host ports;
- clients without an accepted mTLS certificate are rejected at the ingress.

The PostgreSQL 16/17/18 matrix also continues to run the SDK-to-WAL
integration, backup/restore, primary promotion and WAL-retention drills. All
CI identities and services still share one ephemeral runner host; this is
integration evidence, not proof of independent physical hosting or
administration.

## Security boundaries and remaining work

This is an independent HTTP egress observer only when network policy makes it
mandatory. The proxy records the HTTP entity body, route, selected headers,
status and selected response headers at the application boundary. It is not a
packet/TLS-record capture and does not attest provider-internal transforms,
provider-side logs, or what the model internally attended to.

The remaining production requirements are: separately administered agent,
proxy, signer and source-observer hosts/accounts; allowlisted upstream egress;
mTLS on every cross-host hop; KMS/HSM-backed key custody; certificate and
token revocation/rotation; independent encrypted backups and WORM retention;
audit alerting; incident response; least-privilege operators; and independent
security review. The provider proxy's AES-GCM key and Ed25519 signing key are
separate secrets and must have separate access policies.
