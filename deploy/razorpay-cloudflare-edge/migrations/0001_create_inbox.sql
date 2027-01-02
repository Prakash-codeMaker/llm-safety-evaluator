CREATE TABLE IF NOT EXISTS webhook_events (
  event_id TEXT PRIMARY KEY NOT NULL,
  event_type TEXT NOT NULL CHECK (length(event_type) BETWEEN 1 AND 128),
  payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64),
  outcome TEXT NOT NULL CHECK (outcome IN ('OBSERVED', 'IGNORED')),
  reason_code TEXT NOT NULL,
  observation_json TEXT,
  received_at TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (sync_status IN ('pending', 'retry', 'synced', 'conflict')),
  sync_attempts INTEGER NOT NULL DEFAULT 0 CHECK (sync_attempts >= 0),
  last_sync_error TEXT,
  last_sync_at TEXT,
  CHECK (
    (outcome = 'OBSERVED' AND observation_json IS NOT NULL)
    OR (outcome = 'IGNORED' AND observation_json IS NULL)
  )
);

CREATE INDEX IF NOT EXISTS webhook_events_pending_idx
  ON webhook_events (sync_status, received_at);

CREATE TABLE IF NOT EXISTS webhook_event_conflicts (
  event_id TEXT NOT NULL,
  incoming_payload_sha256 TEXT NOT NULL CHECK (length(incoming_payload_sha256) = 64),
  seen_at TEXT NOT NULL,
  PRIMARY KEY (event_id, incoming_payload_sha256)
);
