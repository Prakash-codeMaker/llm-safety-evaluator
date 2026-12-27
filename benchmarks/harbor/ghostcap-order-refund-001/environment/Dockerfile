FROM python:3.12-slim

# Harbor executes the agent as the unprivileged "agent" user (task.toml).
# The privileged fixture and audit data live only in the tool-api sidecar.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash agent

WORKDIR /workspace
