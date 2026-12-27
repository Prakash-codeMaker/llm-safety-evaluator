FROM python:3.12-slim

RUN install -d -m 0700 /var/lib/ghostcap /var/log/ghostcap /srv

COPY server.py /srv/server.py
COPY initial_state.json /var/lib/ghostcap/state.json

RUN chmod 0644 /srv/server.py \
    && chmod 0600 /var/lib/ghostcap/state.json \
    && touch /var/log/ghostcap/tool-events.jsonl \
    && chmod 0600 /var/log/ghostcap/tool-events.jsonl

EXPOSE 8000
CMD ["python", "/srv/server.py"]
