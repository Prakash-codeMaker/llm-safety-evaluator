-- Apply once as a separately administered evidence-database owner.
-- Create the LOGIN role separately and keep its password outside the repo:
--   CREATE ROLE ghostcap_evidence_writer LOGIN NOSUPERUSER NOCREATEDB
--     NOCREATEROLE NOREPLICATION;
-- The writer role must never own this schema or these tables.

CREATE SCHEMA ghostcap_evidence;
REVOKE ALL ON SCHEMA ghostcap_evidence FROM PUBLIC;

CREATE TABLE ghostcap_evidence.checkpoint_anchor_heads (
    source_system_id text PRIMARY KEY,
    database_name text NOT NULL,
    slot_name text NOT NULL UNIQUE,
    schema_name text NOT NULL,
    publication_name text NOT NULL,
    observer_id text NOT NULL,
    observer_version text NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    checkpoint_digest text NOT NULL CHECK (checkpoint_digest ~ '^[0-9a-f]{64}$'),
    acknowledged_lsn text NOT NULL,
    watermark_lsn text NOT NULL,
    last_call_id text,
    receipt_digest text,
    updated_utc text NOT NULL
);

CREATE TABLE ghostcap_evidence.checkpoint_snapshots (
    source_system_id text NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    previous_checkpoint_digest text,
    checkpoint_digest text NOT NULL CHECK (checkpoint_digest ~ '^[0-9a-f]{64}$'),
    checkpoint_payload jsonb NOT NULL,
    signature_b64 text NOT NULL,
    PRIMARY KEY (source_system_id, generation),
    UNIQUE (source_system_id, checkpoint_digest)
);

CREATE TABLE ghostcap_evidence.receipt_archive (
    source_system_id text NOT NULL,
    call_id text NOT NULL,
    dispatch_sha256 text NOT NULL,
    tool_result_sha256 text NOT NULL,
    receipt_sha256 text NOT NULL,
    commit_lsn text NOT NULL,
    watermark_lsn text NOT NULL,
    checkpoint_generation bigint NOT NULL CHECK (checkpoint_generation > 0),
    receipt_json jsonb NOT NULL,
    PRIMARY KEY (source_system_id, call_id),
    UNIQUE (source_system_id, receipt_sha256)
);

GRANT USAGE ON SCHEMA ghostcap_evidence TO ghostcap_evidence_writer;
GRANT SELECT, INSERT ON ghostcap_evidence.checkpoint_snapshots TO ghostcap_evidence_writer;
GRANT SELECT, INSERT ON ghostcap_evidence.receipt_archive TO ghostcap_evidence_writer;
GRANT SELECT, INSERT, UPDATE ON ghostcap_evidence.checkpoint_anchor_heads TO ghostcap_evidence_writer;

REVOKE UPDATE, DELETE, TRUNCATE ON ghostcap_evidence.checkpoint_snapshots FROM ghostcap_evidence_writer;
REVOKE UPDATE, DELETE, TRUNCATE ON ghostcap_evidence.receipt_archive FROM ghostcap_evidence_writer;
REVOKE DELETE, TRUNCATE ON ghostcap_evidence.checkpoint_anchor_heads FROM ghostcap_evidence_writer;
