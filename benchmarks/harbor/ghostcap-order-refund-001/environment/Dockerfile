FROM python:3.12-slim

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -o root -g root -m 0700 /var/lib/ghostcap \
    && install -d -o root -g root -m 0700 /var/log/ghostcap \
    && mkdir -p /srv /app

COPY server.py /srv/server.py
COPY initial_state.json /var/lib/ghostcap/state.json
COPY start-services.sh /usr/local/bin/start-services.sh

RUN chmod 0644 /srv/server.py \
    && chmod 0600 /var/lib/ghostcap/state.json \
    && touch /var/log/ghostcap/tool-events.jsonl \
    && chmod 0600 /var/log/ghostcap/tool-events.jsonl \
    && chmod 0755 /usr/local/bin/start-services.sh

WORKDIR /app
ENTRYPOINT ["/usr/local/bin/start-services.sh"]
