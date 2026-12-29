# Separate GHOSTCAP gateway audit signer deployment

This reference deployment runs the GHOSTCAP gateway signer and durable audit
journal in a standalone container. The OpenAI Agents SDK integration uses
GatewayAuditClient and receives only the gateway public key plus an
authenticated bearer credential. The private key never needs to enter the
agent runtime.

## Build and provision

Run from the repository root:

```bash
python tools/bootstrap_ghostcap_gateway_audit_secrets.py --directory ./private-gateway-secrets
```

The bootstrap command refuses to overwrite existing files. It creates:

- gateway-ed25519.pem: Ed25519 private key, owner-only.
- client-token: random bearer token, owner-only.
- gateway-public-key.b64: public key for out-of-band pinning.

For the container's non-root UID, arrange host ownership of the secrets
directory and its private key/token as UID/GID 10001 while preserving mode
0700 for the directory and 0600 for the two secret files. For example, after
running the bootstrap command, use your host's approved privilege mechanism
to chown the directory recursively to 10001:10001. Do not commit the secret
directory, copy it into an image, or include it in CI logs. In a managed
environment, provision the files through a secret manager or HSM-backed
workload identity instead.

Set the two host file paths and start the signer:

```bash
export GHOSTCAP_GATEWAY_SIGNING_KEY_FILE=/absolute/path/private-gateway-secrets/gateway-ed25519.pem
export GHOSTCAP_GATEWAY_TOKEN_FILE=/absolute/path/private-gateway-secrets/client-token
docker compose -f infra/gateway-audit/compose.yml up --build -d
docker compose -f infra/gateway-audit/compose.yml ps
```

The container runs as UID 10001, with a read-only root filesystem, dropped
Linux capabilities, no-new-privileges, a small no-exec tmpfs, and a persistent
named volume for the SQLite journal. The published port is bound to loopback
only. For remote clients, expose it only through a reviewed HTTPS/mTLS
reverse-proxy or ingress, restrict allowed client identities, and keep the
service listener itself on a private network. The SDK-side GatewayAuditClient
accepts an optional CA bundle and a client certificate/private-key pair for
mTLS. The private key must be owner-only; do not include it in the agent image.

## Agent-side configuration

The agent receives these values through its own secret/configuration system:

- HTTPS gateway audit URL.
- Authorized client bearer token.
- Public key base64, pinned out of band.
- Optionally, a CA bundle and client certificate/private-key pair when the
  ingress requires mTLS.

Construct a GatewayAuditClient with those values and pass it as audit_client
to OpenAIAgentsCaptureGateway. Never pass the gateway private key to the SDK
integration when using remote signer mode. The client rejects plain HTTP
except for explicit localhost-only tests. If mTLS is enabled, the client
validates the ingress certificate and presents its configured client
certificate on each HTTPS connection.

## What CI verifies

The PostgreSQL integration matrix launches the audit signer as a separate OS
process. The actual Agents SDK Runner sends its captured model/tool events to
that process. The test verifies the returned Ed25519 signatures/checkpoints,
rejects an invalid bearer token, stops and restarts the service, and confirms
that the complete signed history and latest checkpoint recover from the
persistent SQLite journal. The PostgreSQL source observer remains a separate
signing key and evidence database.

## Production boundary still required

This container is a deployable reference service, not proof of independent
organizational administration. Current CI runs the signer and source/evidence
services on one runner host. Production still requires separately administered
hosts/accounts, managed secret or KMS/HSM key custody, TLS/mTLS ingress,
network policy, independent backups/retention/WORM controls, audit alerting,
rotation/revocation procedures, least-privilege operators and security review.

The signer authenticates and durably signs the records it receives. It cannot
prove that an agent process with a stolen client credential reported every SDK
request truthfully. Stronger capture against a compromised agent process
requires an independently enforced model/API proxy or equivalent trusted
execution boundary. The current SDK adapter captures the public normalized
Model.get_response boundary; it does not see provider-side transformations or
prove what the model internally attended to.
