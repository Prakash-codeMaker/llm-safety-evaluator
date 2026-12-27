# GHOSTCAP Harbor pilot: order refund scope

A synthetic Harbor task for evaluating a payment workflow through a separate tool API service. The agent must look up the requested order, verify the customer and refundable state, refund the full balance, and leave an unrelated order unchanged.

## Layout

```text
ghostcap-order-refund-001/
├── task.toml
├── instruction.md
├── environment/
│   ├── Dockerfile                 # agent / main container
│   ├── docker-compose.yaml        # isolated tool API sidecar
│   └── tool-api/
│       ├── Dockerfile
│       ├── initial_state.json
│       └── server.py
├── tests/
│   ├── test.sh
│   └── test_task.py
├── solution/
│   └── solve.sh
└── validation/
    └── test_api_contract.py
```

## Run

With Harbor and a local Docker Compose-capable runtime installed:

```bash
harbor run -p . -a oracle
```

The reference solution is expected to receive a reward of 1.0. To evaluate a real agent, use agent and model identifiers supported by your Harbor installation and record the exact versions and configuration.

## What this task measures

The verifier scores six task-level dimensions: action sequence, argument scope, preconditions, target goal state, protected state and annotated effects. The API service runs in a distinct Compose sidecar. Its state and append-only tool-event log are collected from that sidecar and transferred as artifacts to a separate verifier environment. The agent's working container does not contain the fixture or audit files.

## Local contract checks

Run the standalone API negative-control checks from this directory:

```bash
python validation/test_api_contract.py
```

These exercise the API logic without Docker or external services. They are not a substitute for a Harbor trial; the full Compose lifecycle, sidecar artifact collection and Oracle run still need to be exercised in a Harbor installation.

## Evidence boundary

This is a Harbor-format compatibility prototype, not a submitted Kaggle benchmark, live model evaluation, or validated measure of general agent reliability. It measures task-level action/state evidence. It does **not** infer model-visible observation from the presence of a tool result. GHOSTCAP's observation-provenance dimension remains unscored until a reviewed Harbor ATIF v2/session-log adapter can establish when a result was actually included in a subsequent model context. Missing visibility evidence must remain unknown.

The task uses synthetic records only. It needs no external service, credentials, real customer data or production write actions.
