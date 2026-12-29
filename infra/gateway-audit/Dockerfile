FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --gid 10001 ghostcap \
    && useradd --uid 10001 --gid 10001 --home-dir /nonexistent \
       --shell /usr/sbin/nologin --no-create-home ghostcap

WORKDIR /app
COPY pyproject.toml ./pyproject.toml
COPY ghostcap_v06 ./ghostcap_v06

RUN python -m pip install --no-cache-dir . "cryptography>=43.0.0" \
    && mkdir -p /var/lib/ghostcap \
    && chown 10001:10001 /var/lib/ghostcap

USER 10001:10001

EXPOSE 8765
VOLUME ["/var/lib/ghostcap"]

ENTRYPOINT ["python", "-m", "ghostcap_v06.gateway_audit_service"]
CMD [
  "--host", "0.0.0.0",
  "--port", "8765",
  "--journal-path", "/var/lib/ghostcap/gateway-audit.sqlite3",
  "--signing-key-file", "/run/secrets/gateway-ed25519.pem",
  "--bearer-token-file", "/run/secrets/client-token"
]
