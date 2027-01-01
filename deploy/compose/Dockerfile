FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /opt/ghostcap
COPY . /opt/ghostcap

RUN python -m pip install --no-cache-dir \
      ".[sqlite-effect-service,aws-kms]" \
      -r requirements-authorization-witness.txt

USER 10001:10001
