-- GHOSTCAP observer lifecycle rollback anchors
-- Apply after public.ghostcap_run_finalizations and public.ghostcap_audit_clock
-- exist, and before starting the observer service.
-- The observer role receives SELECT plus EXECUTE on narrowly scoped SECURITY
-- DEFINER routines; it never receives direct INSERT/UPDATE/DELETE privileges.
--
-- Before starting an observer, the database owner must register its identity:
-- INSERT INTO public.ghostcap_observer_instances
--     (observer_id, state_instance_id, database_name, database_role)
-- VALUES ('<observer-id>', '<stable-state-instance-id>',
--         current_database(), 'ghostcap_observer');
-- Keep this owner-managed registry intact. A new state_instance_id is a new
-- trust identity and is not self-enrollable by the observer login.

BEGIN;

CREATE TABLE IF NOT EXISTS public.ghostcap_observer_run_anchors (
    observer_id TEXT NOT NULL,
    state_instance_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    initial_audit_watermark BIGINT NOT NULL CHECK (initial_audit_watermark >= 0),
    last_audit_watermark BIGINT NOT NULL CHECK (last_audit_watermark >= 0),
    database_name TEXT NOT NULL,
    database_role TEXT NOT NULL,
    initial_state_sha256 TEXT NOT NULL CHECK (initial_state_sha256 ~ '^[0-9a-f]{64}$'),
    call_count BIGINT NOT NULL DEFAULT 0 CHECK (call_count >= 0),
    pending_call_id TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finalized')),
    trace_sha256 TEXT CHECK (trace_sha256 IS NULL OR trace_sha256 ~ '^[0-9a-f]{64}$'),
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (observer_id, state_instance_id, run_id),
    CHECK (
        (status = 'active' AND trace_sha256 IS NULL)
        OR (status = 'finalized' AND trace_sha256 IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS public.ghostcap_observer_instances (
    observer_id TEXT NOT NULL CHECK (observer_id <> '' AND char_length(observer_id) <= 128),
    state_instance_id TEXT NOT NULL CHECK (state_instance_id <> '' AND char_length(state_instance_id) <= 128),
    database_name TEXT NOT NULL,
    database_role TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (observer_id, state_instance_id)
);

-- Upgrade existing installations. A legacy disabled identity is conservatively
-- treated as already revoked; it must be replaced with a new state-instance ID.
ALTER TABLE public.ghostcap_observer_instances
    ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ;

UPDATE public.ghostcap_observer_instances
   SET revoked_at = COALESCE(registered_at, clock_timestamp())
 WHERE NOT enabled
   AND revoked_at IS NULL;

DO $constraint$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_constraint
         WHERE conname = 'ghostcap_observer_instances_revocation_consistent'
           AND conrelid = 'public.ghostcap_observer_instances'::regclass
    ) THEN
        ALTER TABLE public.ghostcap_observer_instances
            ADD CONSTRAINT ghostcap_observer_instances_revocation_consistent
            CHECK (
                (enabled AND revoked_at IS NULL)
                OR (NOT enabled AND revoked_at IS NOT NULL)
            );
    END IF;
END
$constraint$;

-- Revocation is terminal. Re-enablement or rewriting the revocation marker
-- requires an explicit new state-instance identity and a planned rotation.
CREATE OR REPLACE FUNCTION public.ghostcap_guard_observer_instance_revocation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $function$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'GHOSTCAP observer identity records are retained; revoke and replace instead';
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NOT NEW.enabled OR NEW.revoked_at IS NOT NULL THEN
            RAISE EXCEPTION 'new GHOSTCAP observer identities must start enabled and unrevoked';
        END IF;
        RETURN NEW;
    END IF;

    -- A registry row is a permanent identity record, not a mutable alias.
    -- Moving its key or database binding would otherwise free the old key for
    -- accidental re-registration after revocation.
    IF NEW.observer_id IS DISTINCT FROM OLD.observer_id
       OR NEW.state_instance_id IS DISTINCT FROM OLD.state_instance_id
       OR NEW.database_name IS DISTINCT FROM OLD.database_name
       OR NEW.database_role IS DISTINCT FROM OLD.database_role
       OR NEW.registered_at IS DISTINCT FROM OLD.registered_at THEN
        RAISE EXCEPTION 'GHOSTCAP observer identity fields are immutable; register a new state-instance ID';
    END IF;

    IF OLD.revoked_at IS NOT NULL THEN
        IF NEW.enabled OR NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
            RAISE EXCEPTION 'GHOSTCAP observer identity is permanently revoked; register a new state-instance ID';
        END IF;
        RETURN NEW;
    END IF;

    IF NOT OLD.enabled THEN
        RAISE EXCEPTION 'GHOSTCAP disabled observer identity cannot be reactivated; register a new state-instance ID';
    END IF;

    IF NOT NEW.enabled THEN
        NEW.revoked_at := clock_timestamp();
    ELSIF NEW.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'GHOSTCAP revocation timestamp can only be set when disabling an identity';
    END IF;

    RETURN NEW;
END
$function$;

DROP TRIGGER IF EXISTS ghostcap_observer_instance_revocation_guard
    ON public.ghostcap_observer_instances;
CREATE TRIGGER ghostcap_observer_instance_revocation_guard
BEFORE INSERT OR UPDATE OR DELETE ON public.ghostcap_observer_instances
FOR EACH ROW
EXECUTE FUNCTION public.ghostcap_guard_observer_instance_revocation();

DROP TRIGGER IF EXISTS ghostcap_observer_instance_truncate_guard
    ON public.ghostcap_observer_instances;
CREATE TRIGGER ghostcap_observer_instance_truncate_guard
BEFORE TRUNCATE ON public.ghostcap_observer_instances
FOR EACH STATEMENT
EXECUTE FUNCTION public.ghostcap_guard_observer_instance_revocation();

REVOKE ALL ON FUNCTION public.ghostcap_guard_observer_instance_revocation()
    FROM PUBLIC, ghostcap_app, ghostcap_observer;

REVOKE ALL ON public.ghostcap_observer_run_anchors FROM PUBLIC, ghostcap_app, ghostcap_observer;
GRANT SELECT ON public.ghostcap_observer_run_anchors TO ghostcap_observer;
REVOKE ALL ON public.ghostcap_observer_instances FROM PUBLIC, ghostcap_app, ghostcap_observer;
GRANT SELECT ON public.ghostcap_observer_instances TO ghostcap_observer;

CREATE OR REPLACE FUNCTION public.ghostcap_open_observer_run(
    p_observer_id TEXT,
    p_state_instance_id TEXT,
    p_run_id TEXT,
    p_initial_watermark BIGINT,
    p_initial_state_sha256 TEXT
)
RETURNS VOID
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
BEGIN
    IF p_observer_id IS NULL OR p_observer_id = '' OR char_length(p_observer_id) > 128
       OR p_state_instance_id IS NULL OR p_state_instance_id = '' OR char_length(p_state_instance_id) > 128
       OR p_run_id IS NULL OR p_run_id = '' OR char_length(p_run_id) > 64
       OR p_initial_watermark IS NULL OR p_initial_watermark < 0
       OR p_initial_state_sha256 IS NULL OR p_initial_state_sha256 !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'invalid GHOSTCAP observer run-anchor arguments';
    END IF;

    -- Hold the owner-approved identity row stable until this lifecycle
    -- transaction ends. Disabling the registry row waits for this operation.
    PERFORM 1
      FROM public.ghostcap_observer_instances AS approved
     WHERE approved.observer_id = p_observer_id
       AND approved.state_instance_id = p_state_instance_id
       AND approved.database_name = current_database()::TEXT
       AND approved.database_role = session_user::TEXT
       AND approved.enabled
       AND approved.revoked_at IS NULL
     FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'GHOSTCAP observer/state-instance identity is not owner-registered for this database role';
    END IF;

    INSERT INTO public.ghostcap_observer_run_anchors (
        observer_id, state_instance_id, run_id,
        initial_audit_watermark, last_audit_watermark,
        database_name, database_role, initial_state_sha256,
        call_count, pending_call_id, status, trace_sha256, revision, updated_at
    ) VALUES (
        p_observer_id, p_state_instance_id, p_run_id,
        p_initial_watermark, p_initial_watermark,
        current_database()::TEXT, session_user::TEXT, p_initial_state_sha256,
        0, NULL, 'active', NULL, 0, clock_timestamp()
    );
END
$function$;

CREATE OR REPLACE FUNCTION public.ghostcap_reserve_observer_call(
    p_observer_id TEXT,
    p_state_instance_id TEXT,
    p_run_id TEXT,
    p_call_id TEXT,
    p_expected_call_count BIGINT,
    p_expected_watermark BIGINT
)
RETURNS VOID
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
DECLARE
    changed_rows BIGINT;
BEGIN
    IF p_observer_id IS NULL OR p_state_instance_id IS NULL OR p_run_id IS NULL
       OR p_call_id IS NULL OR p_call_id = '' OR char_length(p_call_id) > 256
       OR p_expected_call_count IS NULL OR p_expected_call_count < 0
       OR p_expected_watermark IS NULL OR p_expected_watermark < 0 THEN
        RAISE EXCEPTION 'invalid GHOSTCAP observer call-reservation arguments';
    END IF;

    -- Hold the owner-approved identity row stable until this lifecycle
    -- transaction ends. Disabling the registry row waits for this operation.
    PERFORM 1
      FROM public.ghostcap_observer_instances AS approved
     WHERE approved.observer_id = p_observer_id
       AND approved.state_instance_id = p_state_instance_id
       AND approved.database_name = current_database()::TEXT
       AND approved.database_role = session_user::TEXT
       AND approved.enabled
       AND approved.revoked_at IS NULL
     FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'GHOSTCAP observer/state-instance identity is not owner-registered for this database role';
    END IF;

    UPDATE public.ghostcap_observer_run_anchors
       SET pending_call_id = p_call_id,
           revision = revision + 1,
           updated_at = clock_timestamp()
     WHERE observer_id = p_observer_id
       AND state_instance_id = p_state_instance_id
       AND run_id = p_run_id
       AND database_name = current_database()::TEXT
       AND database_role = session_user::TEXT
       AND status = 'active'
       AND trace_sha256 IS NULL
       AND pending_call_id IS NULL
       AND call_count = p_expected_call_count
       AND last_audit_watermark = p_expected_watermark;
    GET DIAGNOSTICS changed_rows = ROW_COUNT;
    IF changed_rows <> 1 THEN
        RAISE EXCEPTION 'GHOSTCAP observer call reservation conflicts with anchored run progress';
    END IF;
END
$function$;

CREATE OR REPLACE FUNCTION public.ghostcap_complete_observer_call(
    p_observer_id TEXT,
    p_state_instance_id TEXT,
    p_run_id TEXT,
    p_call_id TEXT,
    p_expected_call_count BIGINT,
    p_expected_watermark BIGINT,
    p_new_watermark BIGINT
)
RETURNS VOID
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
DECLARE
    changed_rows BIGINT;
BEGIN
    IF p_observer_id IS NULL OR p_state_instance_id IS NULL OR p_run_id IS NULL
       OR p_call_id IS NULL OR p_call_id = ''
       OR p_expected_call_count IS NULL OR p_expected_call_count < 0
       OR p_expected_watermark IS NULL OR p_expected_watermark < 0
       OR p_new_watermark IS NULL OR p_new_watermark < p_expected_watermark THEN
        RAISE EXCEPTION 'invalid GHOSTCAP observer call-completion arguments';
    END IF;

    -- Hold the owner-approved identity row stable until this lifecycle
    -- transaction ends. Disabling the registry row waits for this operation.
    PERFORM 1
      FROM public.ghostcap_observer_instances AS approved
     WHERE approved.observer_id = p_observer_id
       AND approved.state_instance_id = p_state_instance_id
       AND approved.database_name = current_database()::TEXT
       AND approved.database_role = session_user::TEXT
       AND approved.enabled
       AND approved.revoked_at IS NULL
     FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'GHOSTCAP observer/state-instance identity is not owner-registered for this database role';
    END IF;

    UPDATE public.ghostcap_observer_run_anchors
       SET call_count = call_count + 1,
           last_audit_watermark = p_new_watermark,
           pending_call_id = NULL,
           revision = revision + 1,
           updated_at = clock_timestamp()
     WHERE observer_id = p_observer_id
       AND state_instance_id = p_state_instance_id
       AND run_id = p_run_id
       AND database_name = current_database()::TEXT
       AND database_role = session_user::TEXT
       AND status = 'active'
       AND trace_sha256 IS NULL
       AND pending_call_id = p_call_id
       AND call_count = p_expected_call_count
       AND last_audit_watermark = p_expected_watermark;
    GET DIAGNOSTICS changed_rows = ROW_COUNT;
    IF changed_rows <> 1 THEN
        RAISE EXCEPTION 'GHOSTCAP observer call completion conflicts with anchored run progress';
    END IF;
END
$function$;

-- Replace the older, unanchored finalizer signature. The new function verifies
-- and finalizes the caller's monotonic run-progress anchor in the same database
-- transaction as the immutable finalization marker.
DROP FUNCTION IF EXISTS public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT);

CREATE OR REPLACE FUNCTION public.ghostcap_finalize_run(
    p_run_id TEXT,
    p_trace_sha256 TEXT,
    p_expected_watermark BIGINT,
    p_observed_call_count BIGINT,
    p_observer_id TEXT,
    p_state_instance_id TEXT
)
RETURNS TABLE (
    state_snapshot JSONB,
    audit_watermark BIGINT,
    database_name TEXT,
    database_role TEXT,
    finalized_at TIMESTAMPTZ,
    observed_call_count BIGINT
)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
DECLARE
    current_watermark BIGINT;
    final_snapshot JSONB;
    final_time TIMESTAMPTZ;
    existing public.ghostcap_run_finalizations%ROWTYPE;
    anchored public.ghostcap_observer_run_anchors%ROWTYPE;
    changed_rows BIGINT;
BEGIN
    IF p_run_id IS NULL OR p_run_id = '' OR char_length(p_run_id) > 64
       OR p_trace_sha256 IS NULL OR p_trace_sha256 !~ '^[0-9a-f]{64}$'
       OR p_expected_watermark IS NULL OR p_observed_call_count IS NULL
       OR p_observed_call_count < 0
       OR p_observer_id IS NULL OR p_observer_id = '' OR char_length(p_observer_id) > 128
       OR p_state_instance_id IS NULL OR p_state_instance_id = ''
       OR char_length(p_state_instance_id) > 128 THEN
        RAISE EXCEPTION 'invalid GHOSTCAP run-finalization arguments';
    END IF;

    -- Hold the owner-approved identity row stable until this lifecycle
    -- transaction ends. Disabling the registry row waits for this operation.
    PERFORM 1
      FROM public.ghostcap_observer_instances AS approved
     WHERE approved.observer_id = p_observer_id
       AND approved.state_instance_id = p_state_instance_id
       AND approved.database_name = current_database()::TEXT
       AND approved.database_role = session_user::TEXT
       AND approved.enabled
       AND approved.revoked_at IS NULL
     FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'GHOSTCAP observer/state-instance identity is not owner-registered for this database role';
    END IF;

    SELECT * INTO anchored
      FROM public.ghostcap_observer_run_anchors
     WHERE observer_id = p_observer_id
       AND state_instance_id = p_state_instance_id
       AND run_id = p_run_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'GHOSTCAP observer lifecycle rollback anchor is missing';
    END IF;
    IF anchored.database_name <> current_database()::TEXT
       OR anchored.database_role <> session_user::TEXT
       OR anchored.call_count <> p_observed_call_count
       OR anchored.last_audit_watermark <> p_expected_watermark
       OR anchored.pending_call_id IS NOT NULL THEN
        RAISE EXCEPTION 'GHOSTCAP local observer state does not match its PostgreSQL lifecycle anchor';
    END IF;

    SELECT * INTO existing FROM public.ghostcap_run_finalizations
     WHERE run_id = p_run_id;
    IF FOUND THEN
        IF existing.trace_sha256 <> p_trace_sha256
           OR existing.database_name <> current_database()::TEXT
           OR existing.database_role <> session_user::TEXT
           OR existing.observed_call_count <> p_observed_call_count
           OR existing.audit_watermark <> anchored.last_audit_watermark
           OR (anchored.status = 'finalized' AND anchored.trace_sha256 <> p_trace_sha256) THEN
            RAISE EXCEPTION 'GHOSTCAP run finalization conflicts with existing marker';
        END IF;
        UPDATE public.ghostcap_observer_run_anchors
           SET status = 'finalized',
               trace_sha256 = p_trace_sha256,
               revision = revision + CASE WHEN status = 'finalized' THEN 0 ELSE 1 END,
               updated_at = clock_timestamp()
         WHERE observer_id = p_observer_id
           AND state_instance_id = p_state_instance_id
           AND run_id = p_run_id;
        RETURN QUERY SELECT existing.state_snapshot, existing.audit_watermark,
            existing.database_name, existing.database_role,
            existing.finalized_at, existing.observed_call_count;
        RETURN;
    END IF;

    -- Update the same row the write trigger changes. This serializes
    -- finalization with in-flight writes and changes a row version so stale
    -- REPEATABLE READ writers conflict.
    UPDATE public.ghostcap_audit_clock
       SET fence_epoch = fence_epoch + 1
     WHERE singleton = TRUE
    RETURNING watermark INTO current_watermark;
    IF current_watermark IS NULL THEN
        RAISE EXCEPTION 'GHOSTCAP audit clock row is missing';
    END IF;

    -- Recheck after acquiring the shared clock lock to handle racing finalizers.
    SELECT * INTO existing FROM public.ghostcap_run_finalizations
     WHERE run_id = p_run_id;
    IF FOUND THEN
        IF existing.trace_sha256 <> p_trace_sha256
           OR existing.database_name <> current_database()::TEXT
           OR existing.database_role <> session_user::TEXT
           OR existing.observed_call_count <> p_observed_call_count
           OR existing.audit_watermark <> anchored.last_audit_watermark
           OR (anchored.status = 'finalized' AND anchored.trace_sha256 <> p_trace_sha256) THEN
            RAISE EXCEPTION 'GHOSTCAP run finalization conflicts with existing marker';
        END IF;
        UPDATE public.ghostcap_observer_run_anchors
           SET status = 'finalized',
               trace_sha256 = p_trace_sha256,
               revision = revision + CASE WHEN status = 'finalized' THEN 0 ELSE 1 END,
               updated_at = clock_timestamp()
         WHERE observer_id = p_observer_id
           AND state_instance_id = p_state_instance_id
           AND run_id = p_run_id;
        RETURN QUERY SELECT existing.state_snapshot, existing.audit_watermark,
            existing.database_name, existing.database_role,
            existing.finalized_at, existing.observed_call_count;
        RETURN;
    END IF;

    IF anchored.status <> 'active' THEN
        RAISE EXCEPTION 'GHOSTCAP finalized lifecycle anchor has no matching finalization marker';
    END IF;
    IF current_watermark <> p_expected_watermark THEN
        RAISE EXCEPTION 'GHOSTCAP finalization refused: audit watermark changed from % to %',
            p_expected_watermark, current_watermark;
    END IF;

    SELECT jsonb_build_object(
        'orders', COALESCE(jsonb_object_agg(
            order_id,
            jsonb_build_object(
                'customer_id', customer_id, 'status', status,
                'total_cents', total_cents, 'refund_status', refund_status,
                'refund_amount_cents', refund_amount_cents
            ) ORDER BY order_id
        ), '{}'::jsonb)
    ) INTO final_snapshot FROM public.orders;

    final_time := clock_timestamp();
    INSERT INTO public.ghostcap_run_finalizations (
        run_id, trace_sha256, audit_watermark, database_name, database_role,
        state_snapshot, observed_call_count, finalized_at
    ) VALUES (
        p_run_id, p_trace_sha256, current_watermark, current_database()::TEXT,
        session_user, final_snapshot, p_observed_call_count, final_time
    );

    UPDATE public.ghostcap_observer_run_anchors
       SET status = 'finalized',
           trace_sha256 = p_trace_sha256,
           revision = revision + 1,
           updated_at = clock_timestamp()
     WHERE observer_id = p_observer_id
       AND state_instance_id = p_state_instance_id
       AND run_id = p_run_id
       AND status = 'active'
       AND pending_call_id IS NULL
       AND call_count = p_observed_call_count
       AND last_audit_watermark = p_expected_watermark;
    GET DIAGNOSTICS changed_rows = ROW_COUNT;
    IF changed_rows <> 1 THEN
        RAISE EXCEPTION 'GHOSTCAP finalization could not advance the lifecycle anchor';
    END IF;

    RETURN QUERY SELECT final_snapshot, current_watermark,
        current_database()::TEXT, session_user::TEXT, final_time, p_observed_call_count;
END
$function$;

REVOKE ALL ON public.ghostcap_observer_instances FROM PUBLIC, ghostcap_app, ghostcap_observer;
GRANT SELECT ON public.ghostcap_observer_instances TO ghostcap_observer;

REVOKE ALL ON FUNCTION public.ghostcap_open_observer_run(TEXT, TEXT, TEXT, BIGINT, TEXT) FROM PUBLIC, ghostcap_app, ghostcap_observer;
REVOKE ALL ON FUNCTION public.ghostcap_reserve_observer_call(TEXT, TEXT, TEXT, TEXT, BIGINT, BIGINT) FROM PUBLIC, ghostcap_app, ghostcap_observer;
REVOKE ALL ON FUNCTION public.ghostcap_complete_observer_call(TEXT, TEXT, TEXT, TEXT, BIGINT, BIGINT, BIGINT) FROM PUBLIC, ghostcap_app, ghostcap_observer;
REVOKE ALL ON FUNCTION public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT, TEXT, TEXT) FROM PUBLIC, ghostcap_app, ghostcap_observer;

GRANT EXECUTE ON FUNCTION public.ghostcap_open_observer_run(TEXT, TEXT, TEXT, BIGINT, TEXT) TO ghostcap_observer;
GRANT EXECUTE ON FUNCTION public.ghostcap_reserve_observer_call(TEXT, TEXT, TEXT, TEXT, BIGINT, BIGINT) TO ghostcap_observer;
GRANT EXECUTE ON FUNCTION public.ghostcap_complete_observer_call(TEXT, TEXT, TEXT, TEXT, BIGINT, BIGINT, BIGINT) TO ghostcap_observer;
GRANT EXECUTE ON FUNCTION public.ghostcap_finalize_run(TEXT, TEXT, BIGINT, BIGINT, TEXT, TEXT) TO ghostcap_observer;

COMMIT;
