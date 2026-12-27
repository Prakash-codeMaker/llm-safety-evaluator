#!/bin/sh
set -eu

python /srv/server.py &
server_pid=$!
trap 'kill "$server_pid" 2>/dev/null || true' TERM INT

# Fail the container if the local synthetic tool service does not become ready.
ready=0
for _ in $(seq 1 50); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=1).read()" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.2
done

if [ "$ready" -ne 1 ]; then
  kill "$server_pid" 2>/dev/null || true
  exit 1
fi

while kill -0 "$server_pid" 2>/dev/null; do
  sleep 1
done
exit 1
