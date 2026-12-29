# Separate GHOSTCAP gateway audit signer deployment

This reference deployment runs the GHOSTCAP gateway signer and durable audit
journal in a standalone container. The OpenAI Agents SDK integration uses
GatewayAuditClient and receives only the gateway public key plus an
authenticated bearer credential. The private key never needs to enter the
agent runtime.

## Provision the signer identity

Run from the repository root:

```bash
python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory ./private-gateway-secrets
```

The bootstrap command refuses to overwrite existing files. It creates:

- `gateway-ed25519.pem`: gateway Ed25519 private key, owner-only.
- `client-token`: random bearer token, owner-only.
- `gateway-public-key.b64`: public key for out-of-band pinning.

For the signer container's non-root UID, arrange host ownership of the secrets
directory and its private key/token as UID/GID 10001 while preserving mode
0700 for the directory and 0600 for the two secret files. Do not commit this
directory, copy it into an image, or include it in CI logs. In a managed
environment, provision the signing key through a secret manager or KMS/HSM
workload identity instead.

## Local development only

For local development on one machine, the simple compose file publishes the
plain HTTP listener to loopback. It is not the remote deployment profile:

```bash
export GHOSTCAP_GATEWAY_SIGNING_KEY_FILE=/absolute/path/private-gateway-secrets/gateway-ed25519.pem
export GHOSTCAP_GATEWAY_TOKEN_FILE=/absolute/path/private-gateway-secrets/client-token
docker compose -f infra/gateway-audit/compose.yml up --build -d
docker compose -f infra/gateway-audit/compose.yml ps
```

The signer container runs as UID 10001, with a read-only root filesystem,
dropped Linux capabilities, no-new-privileges, a small no-exec tmpfs, and a
persistent named volume for the SQLite journal. The direct listener is
loopback-only and should never be exposed to remote agents.

## Remote deployment with mutual TLS

For remote clients, use the mTLS compose profile. It creates two networks:
the signer is attached only to an internal network, while the ingress joins
that private network and the agent-facing network. **The signer has no
published host port.** Only the ingress publishes TCP 8443, and it requires a
trusted client certificate before forwarding any path, including health
checks. The gateway's existing bearer-token authentication remains required
after the TLS handshake.

The deployment expects four separately provisioned file groups:

| File | Read by | Purpose |
|---|---|---|
| Gateway private key and bearer token | Signer UID 10001 | Event signing and application client authentication |
| Ingress server certificate and private key | Ingress UID 101 | Authenticate the gateway endpoint to clients |
| Dedicated client CA certificate | Ingress UID 101 | Verify agent client certificates |
| Server CA bundle and client certificate/private key | Agent process | Verify the ingress and authenticate the agent |

Use **different issuing CAs** for server and client identities. The client CA
private key should remain offline or in a managed certificate authority; it
must not be mounted into the ingress. Issue a distinct client certificate to
each agent workload so that clients can be attributed and rotated separately.
This reference Nginx configuration does not yet load a CRL: certificate
revocation in a production deployment requires a configured CRL/OCSP policy
or client-CA rotation plus an ingress reload. The server certificate must
contain the public DNS name used by clients in its Subject Alternative Name.
Do not disable hostname verification.

Provision the gateway signing key/token files with UID/GID 10001 and mode
0600. Provision the ingress certificate/key and client CA certificate so the
unprivileged Nginx identity (UID/GID 101) can read them; keep the ingress
private key owner-only. Provision the agent private key separately with mode
0600 and never copy the gateway signing private key to the agent.

Set the paths and choose an immutable, digest-pinned Nginx unprivileged image
reference approved by your deployment process:

```bash
export GHOSTCAP_GATEWAY_SIGNING_KEY_FILE=/absolute/path/private-gateway-secrets/gateway-ed25519.pem
export GHOSTCAP_GATEWAY_TOKEN_FILE=/absolute/path/private-gateway-secrets/client-token
export GHOSTCAP_GATEWAY_INGRESS_CERT_FILE=/absolute/path/ingress-secrets/gateway-ingress.crt
export GHOSTCAP_GATEWAY_INGRESS_KEY_FILE=/absolute/path/ingress-secrets/gateway-ingress.key
export GHOSTCAP_GATEWAY_CLIENT_CA_FILE=/absolute/path/ingress-secrets/client-ca.crt
export NGINX_IMAGE='nginxinc/nginx-unprivileged@sha256:[approved-image-digest]'
export GHOSTCAP_GATEWAY_BIND_ADDRESS=0.0.0.0
export GHOSTCAP_GATEWAY_INGRESS_PORT=8443

docker compose -f infra/gateway-audit/compose.mtls.yml up -d
docker compose -f infra/gateway-audit/compose.mtls.yml ps
```

The example bind address above is appropriate only when the host firewall,
security group and network policy restrict inbound access to the intended
agent network. Prefer a private interface or a separately managed load
balancer when possible. Do not expose the signer service port.

The ingress uses TLS 1.2 or 1.3, requires a client certificate issued by the
configured client CA, and forwards traffic over the private Compose network.
The upstream hop from ingress to signer is plain HTTP inside this same-host
internal Docker network. Do not stretch this network across hosts: for a
multi-host deployment, use TLS/mTLS or a private authenticated service mesh on
the ingress-to-signer hop as well.
The signer still checks the bearer token and signs the event chain with its
own Ed25519 private key. The ingress and signer each run as non-root identities
with read-only root filesystems, dropped Linux capabilities and no-new-privileges.

Configure the agent's `GatewayAuditClient` with the HTTPS URL, bearer token,
gateway public key pinned out of band, server CA bundle, and its own client
certificate/private key:

```python
audit_client = GatewayAuditClient(
    base_url="https://gateway.example.internal:8443",
    bearer_token=GATEWAY_CLIENT_TOKEN,
    trusted_public_key_b64=GATEWAY_PUBLIC_KEY_B64,
    ca_bundle_file="/run/secrets/gateway-server-ca.crt",
    client_certificate_file="/run/secrets/agent-client.crt",
    client_private_key_file="/run/secrets/agent-client.key",
)
```

The client validates the server certificate and hostname, presents its client
certificate, and then authenticates with the bearer token. Keep the client
private key owner-only. Do not set
`allow_insecure_localhost_for_testing=True` in a deployed workload.

## What CI verifies

The PostgreSQL matrix builds the signer container and starts it behind the
same mTLS ingress profile. It uses separate temporary server and client CAs,
then proves:

- a signed event can be appended, read back and verified through the ingress;
- the returned signed checkpoint verifies against the pinned gateway public key;
- a caller without a client certificate is rejected during the TLS handshake;
- a valid client certificate with an invalid bearer token is rejected by the signer;
- the signer container has no published host port.

The existing SDK-to-WAL integration also verifies event-time signing, signer
restart recovery, PostgreSQL 16/17/18 behavior and strict evidence evaluation.
The CI identities and containers share one ephemeral runner host; this is
deployment integration evidence, not proof of separate physical hosting or
organizational administration.

## Agent-side SDK capture configuration

The agent receives only these values through its own secret/configuration
system: HTTPS gateway URL, authorized bearer token, out-of-band public key
pin, server CA bundle, and its client certificate/private key. Pass the
GatewayAuditClient as `audit_client` to
`OpenAIAgentsCaptureGateway`. Never pass the gateway private key to the SDK
integration when using remote signer mode.

## Production trust boundaries still required

The mTLS ingress protects the transport and authenticates client identities;
it does not make a client-reported SDK event truthful. A compromised agent
process that holds valid client credentials could still omit or fabricate
events it submits. Stronger capture against a compromised agent requires an
independently enforced model/API proxy or equivalent trusted execution
boundary that observes provider-bound requests and responses outside the agent
process.

The Compose profile is a deployable reference, not proof of independent
organizational administration. Production still requires separately
administered hosts/accounts for the agent, signer and source observer; managed
secret or KMS/HSM key custody; independent backups and retention/WORM controls;
network policy; certificate and bearer-token rotation/revocation procedures;
audit alerting; least-privilege operators; and independent security review.
The current SDK adapter captures the public normalized
`Model.get_response` boundary. It does not capture exact provider HTTP wire
bytes, provider-side logs, hidden provider transformations or model attention.
