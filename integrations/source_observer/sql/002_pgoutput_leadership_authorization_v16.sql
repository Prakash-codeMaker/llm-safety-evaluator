-- Apply as the separately administered evidence-database owner after 001.
-- This migration adds an independent leadership control plane. The runtime
-- evidence writer receives SELECT only; only the control-plane administrator
-- may insert or rotate an authorization.
ALTER TABLE ghostcap_evidence.checkpoint_anchor_heads
    ADD COLUMN IF NOT EXISTS leadership_epoch bigint NOT NULL DEFAULT 0
        CHECK (leadership_epoch >= 0),
    ADD COLUMN IF NOT EXISTS leader_id text;

ALTER TABLE ghostcap_evidence.receipt_archive
    ADD COLUMN IF NOT EXISTS leadership_epoch bigint NOT NULL DEFAULT 0
        CHECK (leadership_epoch >= 0),
    ADD COLUMN IF NOT EXISTS leader_id text;

CREATE TABLE IF NOT EXISTS ghostcap_evidence.leadership_authorizations (
    source_system_id text PRIMARY KEY,
    leadership_epoch bigint NOT NULL CHECK (leadership_epoch > 0),
    leader_id text NOT NULL,
    token_sha256 text NOT NULL CHECK (token_sha256 ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL,
    updated_utc text NOT NULL
);

CREATE OR REPLACE FUNCTION ghostcap_evidence.enforce_monotonic_leadership_epoch()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.leadership_epoch <= OLD.leadership_epoch THEN
        RAISE EXCEPTION 'leadership epoch must increase strictly';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS leadership_epoch_must_increase
    ON ghostcap_evidence.leadership_authorizations;
CREATE TRIGGER leadership_epoch_must_increase
BEFORE UPDATE ON ghostcap_evidence.leadership_authorizations
FOR EACH ROW
EXECUTE FUNCTION ghostcap_evidence.enforce_monotonic_leadership_epoch();

GRANT USAGE ON SCHEMA ghostcap_evidence TO ghostcap_evidence_writer;
REVOKE ALL ON ghostcap_evidence.leadership_authorizations FROM PUBLIC;
REVOKE ALL ON ghostcap_evidence.leadership_authorizations FROM ghostcap_evidence_writer;
GRANT SELECT ON ghostcap_evidence.leadership_authorizations TO ghostcap_evidence_writer;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE
    ON ghostcap_evidence.leadership_authorizations
    FROM ghostcap_evidence_writer;
