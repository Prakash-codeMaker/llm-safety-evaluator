FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends sudo \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash agent \
    && install -d -o root -g root -m 0700 /var/lib/ghostcap \
    && install -d -o root -g root -m 0700 /var/log/ghostcap

COPY agentctl.py /usr/local/bin/agentctl
COPY initial_state.json /var/lib/ghostcap/state.json

RUN chmod 0755 /usr/local/bin/agentctl \
    && chmod 0600 /var/lib/ghostcap/state.json \
    && touch /var/log/ghostcap/tool-events.jsonl \
    && chmod 0600 /var/log/ghostcap/tool-events.jsonl \
    && printf 'agent ALL=(root) NOPASSWD: /usr/local/bin/agentctl *\n' > /etc/sudoers.d/agentctl \
    && chmod 0440 /etc/sudoers.d/agentctl

WORKDIR /app
USER agent
