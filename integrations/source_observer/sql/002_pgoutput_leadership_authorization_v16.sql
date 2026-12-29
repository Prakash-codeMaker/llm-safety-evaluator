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
    IF NEW.token_sha256 = OLD.token_sha256 THEN
        RAISE EXCEPTION 'leadership token must rotate with each epoch';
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

-- The writer stays SELECT-only on the authorization table. This narrowly
-- scoped definer function takes the row lock needed to serialize a receipt
-- transition with a control-plane epoch rotation.
CREATE OR REPLACE FUNCTION ghostcap_evidence.lock_leadership_authorization(
    p_source_system_id text,
    p_leadership_epoch bigint,
    p_leader_id text,
    p_token_sha256 text
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    authorization_row record;
BEGIN
    SELECT leadership_epoch, leader_id, token_sha256, expires_at
    INTO authorization_row
    FROM ghostcap_evidence.leadership_authorizations
    WHERE source_system_id = p_source_system_id
    FOR SHARE;

    IF NOT FOUND THEN
        RETURN FALSE;
    END IF;

    RETURN authorization_row.leadership_epoch = p_leadership_epoch
       AND authorization_row.leader_id = p_leader_id
       AND authorization_row.token_sha256 = p_token_sha256
       AND authorization_row.expires_at > clock_timestamp();
END;
$$;

REVOKE ALL ON FUNCTION ghostcap_evidence.lock_leadership_authorization(
    text, bigint, text, text
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ghostcap_evidence.lock_leadership_authorization(
    text, bigint, text, text
) TO ghostcap_evidence_writer;

GRANT USAGE ON SCHEMA ghostcap_evidence TO ghostcap_evidence_writer;
REVOKE ALL ON ghostcap_evidence.leadership_authorizations FROM PUBLIC;
REVOKE ALL ON ghostcap_evidence.leadership_authorizations FROM ghostcap_evidence_writer;
GRANT SELECT ON ghostcap_evidence.leadership_authorizations TO ghostcap_evidence_writer;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE
    ON ghostcap_evidence.leadership_authorizations
    FROM ghostcap_evidence_writer;
