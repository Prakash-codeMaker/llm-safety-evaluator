# GHOSTCAP local observer gateway prototype

Status: signed gateway, Linux separate-UID integration test, systemd worker profile, and a restricted OpenAI Agents SDK runtime adapter are implemented on this branch. Production assurance still depends on applying equivalent ACLs to the real protected backends and host.

## What is implemented

`ghostcap_v06.observer_gateway` adds a small observer-owned journal and a
registered local-Python tool gateway. The gateway records its own observations
rather than accepting producer-authored observer events:

- A fresh run ID and controller-supplied nonce are bound to a signed
  `session_start` record. Only the nonce hash is persisted.
- The gateway allocates observer call IDs and contiguous sequence numbers.
- It records a signed `dispatch` before calling the registered function, then
  records a signed `response` or `transport_error` after it returns or raises.
- Each Ed25519 signature covers canonical strict JSON. Every signed record is
  linked to the preceding signed record by SHA-256.
- SQLite uses an append-only record table with update/delete-denying triggers.
  The journal uses a private directory and restrictive file permissions on
  POSIX systems.
- A close with unresolved dispatches writes explicit `coverage_gap` records
  and a signed `session_close` with `terminal_status=incomplete`.
- `verify_observer_stream` checks signature, run/nonce binding, record order,
  chain continuity, record uniqueness and close completeness.
- `reconcile_observer_trace` compares producer `tool_call`/`tool_result`
  events against the observer dispatch and terminal records. Missing, extra,
  mismatched or ambiguous calls fail reconciliation.

This package does not alter `OpenAIAgentsHooks`, the capture service, or
GHOSTCAP's existing `strict_success` calculation. Observer reconciliation is a
separate result and must not be treated as part of strict success until a
runtime integration enforces coverage.

## Crash recovery after observer-process loss

A worker crash is different from a normal controller-requested close. A stale
session must not be reopened or silently completed: even if the crash happened
before the first tool call, the run did not reach its normal shutdown protocol.

After the process supervisor has independently confirmed that the prior
observer worker is stopped, an operator recovery process can load the same
observer database and the same pinned Ed25519 private key, then finalize the
stale run:

```python
restarted_journal = ObserverJournal(
    "observer-data/observer.sqlite3",
    private_key_pem=observer_private_key_pem,
    observer_id="local-python-observer",
    key_id="observer-key-2026-01",
)

restarted_journal.recover_interrupted_session(
    run_id=stale_run_id,
    observer_nonce=controller_issued_nonce,
)
records = restarted_journal.export_records(stale_run_id)
```

Recovery verifies the stored signed journal prefix, sequence, hash chain,
record digests, observer identity, key and original nonce before appending
anything. A wrong nonce, different signing key, modified prefix, or already
closed session is rejected without appending a recovery record.

A successful recovery appends a signed `session_interrupted` marker, writes
`coverage_gap` records for dispatches without terminal observer records, and
closes the stream with `terminal_status=incomplete`. The verifier treats the
session as incomplete even when no tool dispatch occurred before the crash.
The marker is terminal: no subsequent dispatch or response record is accepted.

**Important recovery boundary:** the caller must establish out-of-band that
the old observer process has stopped; this method is not a process-liveness
detector or distributed lease. Recovery never resumes or retries a tool call.
When a crash happens after an external system accepted a write but before the
observer recorded its response, the external side effect may be uncertain.
Reconcile against the authoritative backend using the original idempotency
identity before taking any further action. Never infer that the write failed
or blindly submit it again. A recovered incomplete stream cannot satisfy
observer-bound execution assurance.

## Minimal local usage

Install the optional signing dependency:

```bash
python -m pip install -e ".[observer-gateway]"
```

Create the observer key in the observer trust domain and retain the private
key there. The example below is a same-process prototype; do not copy this
key-generation pattern into a production deployment without an operator-owned
key lifecycle.

```python
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverJournal,
    reconcile_observer_trace,
)

private_key = Ed25519PrivateKey.generate()
private_pem = private_key.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
)

journal = ObserverJournal(
    Path("observer-data/observer.sqlite3"),
    private_key_pem=private_pem,
    observer_id="local-python-observer",
    key_id="observer-key-2026-01",
)

# The application should expose only the gateway's route names and invoke
# method to the agent. Do not separately hand the callable to the agent.
gateway = LocalPythonToolGateway(
    journal,
    run_id="run-123",
    observer_nonce="controller-generated-random-value-at-least-32-chars",
    tools={"lookup_record": lambda record_id: {"record_id": record_id}},
)

result = gateway.invoke(
    "producer-call-1",
    "lookup_record",
    {"record_id": "R-17"},
)
close_record = gateway.close()

observer_records = gateway.evidence_records()
report = reconcile_observer_trace(
    [
        {
            "kind": "tool_call",
            "call_id": "producer-call-1",
            "tool": "lookup_record",
            "arguments": {"record_id": "R-17"},
        },
        {
            "kind": "tool_result",
            "call_id": "producer-call-1",
            "ok": True,
            "result": result,
        },
    ],
    observer_records,
    public_key_pem=journal.public_key_pem,
    expected_run_id="run-123",
    observer_nonce="controller-generated-random-value-at-least-32-chars",
)
assert report["observer_reconciliation_complete"]
```

The verifier should receive the public key from a separately pinned trust
store, not from a public key supplied by the same producer whose evidence is
being verified. The nonce must come from a trusted run controller, not from
the agent or producer.

## OpenAI Agents SDK runtime enforcement

Install both optional integrations:

```bash
python -m pip install ".[openai-agents,observer-gateway]"
```

In the producer process, construct the ordinary Agent with local
`FunctionTool` definitions for their names and JSON schemas, then replace
their invocation callbacks before running it:

```python
from agents import Agent, Runner, function_tool
from ghostcap_v06 import (
    ObserverBackedOpenAIAgentsHooks,
    RemotePythonToolGateway,
    wrap_openai_agents_agent,
)

# These local functions are schema placeholders only. They must not contain
# backend credentials or a direct path to protected systems.
@function_tool
def lookup_record(record_id: str) -> dict:
    """Look up a record through the protected observer worker."""
    raise RuntimeError("producer-side placeholder must not execute")

agent = Agent(
    name="Record assistant",
    instructions="Use the registered lookup tool.",
    tools=[lookup_record],
)
producer_gateway = RemotePythonToolGateway(
    "http://127.0.0.1:8765",
    producer_token=producer_token,
)
agent = wrap_openai_agents_agent(agent, producer_gateway)

hooks = ObserverBackedOpenAIAgentsHooks(
    result_success=lambda value: (
        isinstance(value, dict) and value.get("found") is True
    )
)
result = await Runner.run(agent, input="Look up R-17.", hooks=hooks)
```

The trusted run controller, in a separate trust domain, closes the worker and
receives the signed evidence stream:

```python
from ghostcap_v06 import ObserverGatewayController

controller = ObserverGatewayController(
    "http://127.0.0.1:8765",
    controller_token=controller_token,
)
observer_export = controller.close_and_export()

report = hooks.evaluate(
    contract,
    initial_state,
    final_state,
    observer_records=observer_export["records"],
    observer_public_key_pem=pinned_observer_public_key_pem,
    expected_observer_run_id=expected_run_id,
    observer_nonce=controller_issued_nonce,
)
```

The `/close` endpoint returns the signed stream only in its
controller-authenticated response. The producer credential still has no
close authority and no evidence read endpoint. The final export is bounded to
16 MiB; larger runs require a separately administered local evidence export
rather than increasing the producer's permissions. The remote HTTP client
does not follow redirects, so its producer/controller bearer credential is
never intentionally forwarded to a redirect destination.

This adapter covers only local `FunctionTool` execution. It does not wrap
MCP servers, hosted MCP, web/computer tools, handoffs or nested agents; these
are rejected at configuration time. It is not a substitute for process
isolation: the producer must not have direct backend credentials or a
secondary network route around the observer. Keep the signing key and all
protected tool implementations inside the worker OS identity.

## Backend-signed action receipts

For protected writes, the worker can inject an observer-owned
`ObserverToolContext` into a protected tool function that explicitly declares
a keyword-only `observer_context` parameter. This gives the protected
implementation the observer run ID and SDK tool-call ID without adding those
values to the model-visible tool schema or accepting them from tool arguments.
A producer-supplied `observer_context` field is rejected.

The observer-backed Agent evaluator can additionally verify contract-declared
`required_backend_actions` using GHOSTCAP's existing
`verify_action_receipt_assurance` path. It extracts backend-signed receipts
from the tool results, verifies them against an independently pinned backend
policy, public key and source-system mapping, and requires the full producer
trace to reconcile with the signed observer stream. The report adds
`action_receipt_assurance` and `observer_bound_execution_assured`; task
`strict_success` remains a separate score and is not rewritten by backend
receipt verification.

See [GHOSTCAP observer-bound backend receipts](GHOSTCAP_OBSERVER_BACKEND_RECEIPTS.md)
for the full runtime pattern, trust inputs and assurance limits. The executable
integration test uses the repository's sandbox refund backend; real production
backends must enforce authentication, policy, mutation and transaction-bound
receipt creation inside the resource-owning service.

## Separate worker-process deployment

For the stronger deployment shape, create the `ObserverJournal`,
`LocalPythonToolGateway`, and HTTP server inside a dedicated observer worker
process. Load tool implementations and the signing key only inside that
process. The producer process should receive only the loopback URL and a
producer-scoped token and construct a `RemotePythonToolGateway` client. The
trusted run controller holds a different controller-scoped token; it alone
may close the observer session. The producer cannot terminate its own observer
session or declare its own evidence complete.

Observer worker process (run under a dedicated OS account with read access to
the signing key and protected tool credentials):

```python
from pathlib import Path
from ghostcap_v06 import (
    LocalPythonToolGateway,
    ObserverJournal,
    create_observer_gateway_server,
)

# Import/load the protected tool implementations inside this process only.
from protected_tools import lookup_record, update_record

journal = ObserverJournal(
    Path("/var/lib/ghostcap-observer/events.sqlite3"),
    private_key_pem=Path("/etc/ghostcap-observer/observer-ed25519.pem").read_bytes(),
    observer_id="observer-worker-01",
    key_id="observer-key-2026-01",
)
gateway = LocalPythonToolGateway(
    journal,
    run_id="run-123",
    observer_nonce=controller_nonce,
    tools={
        "lookup_record": lookup_record,
        "update_record": update_record,
    },
)
server = create_observer_gateway_server(
    gateway,
    producer_token=producer_gateway_token,
    controller_token=controller_gateway_token,
    host="127.0.0.1",
    port=8765,
)
try:
    server.serve_forever()
finally:
    server.server_close()
```

Producer process:

```python
from ghostcap_v06 import RemotePythonToolGateway

gateway = RemotePythonToolGateway(
    "http://127.0.0.1:8765",
    producer_token=producer_gateway_token,
)
result = gateway.invoke(
    "producer-call-1",
    "lookup_record",
    {"record_id": "R-17"},
)
```

Trusted run-controller process (the producer must not receive this token):

```python
from ghostcap_v06 import ObserverGatewayController

controller = ObserverGatewayController(
    "http://127.0.0.1:8765",
    controller_token=controller_gateway_token,
)
close_record = controller.close()
```

The HTTP surface contains producer-authenticated `GET /tools` and
`POST /invoke`, controller-authenticated `POST /close`, plus an unauthenticated
non-sensitive `GET /health`.
There is no observer-record read/write, signing, sequence-allocation, or
signature-submission endpoint. The server binds to loopback only, rejects
unknown JSON fields, and authenticates requests with constant-time bearer
token comparisons. Request sockets have a 10-second timeout by default, and
the server admits at most 32 concurrent handler threads by default. Slow or
incomplete request bodies receive HTTP 408; when all handler slots are occupied,
new connections receive HTTP 503 with Retry-After rather than spawning another
thread. Operators can tune these limits through the
request_timeout_seconds and max_concurrent_requests arguments when creating
the server. Producer and controller credentials must be different;
the producer client has no close method. The worker must be started and
configured by the operator; the library does not automatically launch or
supervise it. Provision both tokens over a trusted control channel and revoke
them when their run ends.

For actual bypass resistance, run the worker with a separate OS identity,
keep underlying credentials and tool modules inaccessible to the producer,
and apply firewall/egress policy so the producer cannot reach the protected
tool endpoints directly. A separate process under the same unrestricted OS
account is useful isolation but is not, by itself, proof against a producer
that can read the worker's files or reach the same backend.

## Important security boundary

**This first slice is not a sandbox and does not prove that hostile Python code
cannot bypass the gateway.** Python object privacy is conventional, not an
isolation boundary. A caller in the same interpreter may introspect private
attributes, retain and invoke a callable it already owns, or otherwise execute
code outside the wrapper. The journal's private key is also only as isolated
as the process and filesystem account that hold it.

The current adversarial tests prove API-level properties: producer-supplied
signatures/sequences are not accepted by the gateway call interface, duplicate
call IDs are rejected, and an unregistered route does not execute through the
gateway. They do **not** prove resistance to arbitrary code executing in the
same interpreter, nor do they prove OS-level prevention of direct tool calls.

The repository now includes an operator-configured worker entry point
(`ghostcap-observer-worker`), a hardened systemd unit, an example worker
configuration, and a Linux root-only integration test. See
[`docs/GHOSTCAP_OBSERVER_OS_ISOLATION.md`](GHOSTCAP_OBSERVER_OS_ISOLATION.md).
The CI test runs the protected backend, observer and producer under three
different numeric UIDs/GIDs. It verifies that the producer can use the gateway
but cannot read the observer key or journal, connect to the protected backend
Unix socket, signal the observer process, or close the session.

This is an executable proof of the tested Linux filesystem/Unix-socket and
process-identity boundary, not a universal producer-compromise guarantee.
Operators must reproduce and verify the same enforcement for every real
backend and alternate route; a producer that has a second credential or
network route to the backend can still bypass the gateway.

The gateway observes its own function dispatch and returned value. It does not
prove that an external system committed a side effect; that requires independent
evidence from the system of record. A missing close, observer crash, or
unresolved dispatch means observer completeness is false.

## Adversarial coverage

`tests/test_ghostcap_observer_gateway.py` covers:

- valid signed dispatch/response and producer-stream reconciliation;
- producer attempts to provide signature/sequence fields through the gateway
  API and attempts to use an unregistered route;
- duplicate producer call IDs;
- tool exceptions and signed terminal error observations;
- record tampering, reordering, duplication, middle-record deletion and
  replay under another run ID or nonce;
- interruption between dispatch and response, resulting in a signed coverage
  gap and incomplete session;
- producer-side omission, observer-side extra dispatch and argument mismatch.

The HTTP tests also exercise producer- and controller-authenticated loopback
client/server roles, verify the producer cannot close the session, reject
producer-supplied signature/sequence fields, reject non-loopback binds, and
confirm there is no record read/write endpoint.

`tests/test_ghostcap_observer_os_isolation.py` and
`.github/workflows/observer-os-isolation.yml` add the separate-UID
integration test. The test runs only on Linux as root; the dedicated CI job
uses `sudo`. It is intentionally separate from the ordinary cross-version
unit matrix, which skips it when it lacks permission to create distinct
process identities.
