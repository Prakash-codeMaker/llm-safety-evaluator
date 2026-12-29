FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --gid 10002 ghostcap-proxy \
    && useradd --uid 10002 --gid 10002 --home-dir /nonexistent \
       --shell /usr/sbin/nologin --no-create-home ghostcap-proxy

WORKDIR /app
COPY pyproject.toml ./pyproject.toml
COPY ghostcap_v06 ./ghostcap_v06

RUN python -m pip install --no-cache-dir . "cryptography>=43.0.0" \
    && mkdir -p /var/lib/ghostcap \
    && chown 10002:10002 /var/lib/ghostcap

USER 10002:10002

EXPOSE 8766
VOLUME ["/var/lib/ghostcap"]

ENTRYPOINT ["python", "-m", "ghostcap_v06.provider_api_proxy"]
CMD ["--host", "0.0.0.0", "--port", "8766", "--journal-path", "/var/lib/ghostcap/provider-audit.sqlite3", "--signing-key-file", "/run/secrets/provider-ed25519.pem", "--bearer-token-file", "/run/secrets/proxy-client-token", "--provider-api-key-file", "/run/secrets/provider-api-key", "--upstream-base-url", "https://api.openai.com"]
