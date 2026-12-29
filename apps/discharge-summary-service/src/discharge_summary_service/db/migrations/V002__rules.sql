-- The rules of a job, enforced for every login whatever the calling code does.
-- A refused rule raises SQLSTATE DS001 with the rule's name in domain/rules.py as its message, and nothing else.
-- The login is session_user, which SET ROLE does not change. Routines run with the owner's rights.
-- Implements: T-210, FR-DRAFT-12, FR-REV-04, FR-RES-09, SC-21, SC-30, SC-46

CREATE FUNCTION ds.refuse(rule text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION USING ERRCODE = 'DS001', MESSAGE = rule;
END
$$;

CREATE FUNCTION ds.writing_login() RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE session_user
        WHEN 'ds_api' THEN 'api'
        WHEN 'ds_worker' THEN 'worker'
        WHEN 'ds_restore' THEN 'restore'
        ELSE 'none'
    END
$$;

-- A restore gives the original time, everyone else gets now.
CREATE FUNCTION ds.time_of(given timestamptz) RETURNS timestamptz
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF ds.writing_login() <> 'restore' THEN
        RETURN now();
    END IF;
    IF given IS NULL OR given > now() THEN
        PERFORM ds.refuse('original_time');
    END IF;
    RETURN given;
END
$$;

-- No hold in force and at least 12 hours since the last one ended.
CREATE FUNCTION ds.check_no_hold(p_job_id text, p_last_lift_at timestamptz) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM ds.legal_holds h WHERE h.job_id = p_job_id AND h.lifted_at IS NULL) THEN
        PERFORM ds.refuse('hold');
    END IF;
    IF now() - p_last_lift_at < interval '12 hours' THEN
        PERFORM ds.refuse('recent_lift');
    END IF;
END
$$;

-- --- Jobs ---------------------------------------------------------------------------------------------------

-- First failure, closing time and reason of a job in its new state, and the 30 days of a restored closure.
CREATE FUNCTION ds.set_times_and_reason(job ds.jobs) RETURNS ds.jobs
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    is_restore constant boolean := ds.writing_login() = 'restore';
    found_reason ds.reasons;
BEGIN
    SELECT * INTO found_reason FROM ds.reasons r WHERE r.kind = 'failure' AND r.exact_reason = job.exact_reason;
    IF (job.state = 'failed' AND found_reason.for_failed IS NOT TRUE)
        OR (job.state = 'filing failed' AND found_reason.for_filing IS NOT TRUE)
        OR (job.state NOT IN ('failed', 'filing failed') AND job.exact_reason IS NOT NULL) THEN
        PERFORM ds.refuse('reason');
    END IF;
    job.general_reason := found_reason.general_reason;

    IF job.first_failed_at IS NULL AND job.state = 'filing failed' THEN
        job.first_failed_at := now();
    END IF;

    IF job.state IN ('filed', 'filed by hand', 'not needed', 'closed', 'rejected', 'expired', 'cancelled', 'failed') THEN
        IF NOT is_restore THEN
            job.finished_at := now();
        ELSIF job.finished_at IS NULL THEN
            IF job.state IN ('filed by hand', 'not needed', 'closed') THEN
                PERFORM ds.refuse('original_time');
            END IF;
            job.finished_at := now();
        END IF;
    ELSE
        job.finished_at := NULL;
    END IF;

    IF job.first_failed_at > now() OR job.finished_at > now() THEN
        PERFORM ds.refuse('original_time');
    END IF;
    IF is_restore AND job.state = 'closed'
        AND (job.first_failed_at IS NULL OR job.finished_at - job.first_failed_at < interval '30 days') THEN
        PERFORM ds.refuse('too_early');
    END IF;
    RETURN job;
END
$$;

CREATE FUNCTION ds.jobs_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    login constant text := ds.writing_login();
BEGIN
    IF login = 'restore' THEN
        IF NEW.state NOT IN ('filing failed', 'filed', 'filed by hand', 'not needed', 'closed', 'rejected', 'expired',
                             'cancelled', 'failed') THEN
            PERFORM ds.refuse('start_state');
        END IF;
        NEW.content_status := 'lost';
    ELSE
        IF login <> 'api' OR NEW.state <> 'queued' THEN
            PERFORM ds.refuse('start_state');
        END IF;
        NEW.content_status := 'none';
        NEW.created_at := now();
        NEW.first_failed_at := NULL;
        NEW.finished_at := NULL;
    END IF;
    NEW.updated_at := now();
    NEW.last_lift_at := NULL;
    NEW.copy_conflict_at := NULL;
    NEW.used_record_protected_at := NULL;
    NEW := ds.set_times_and_reason(NEW);
    RETURN NEW;
END
$$;
CREATE TRIGGER jobs_insert BEFORE INSERT ON ds.jobs
    FOR EACH ROW EXECUTE FUNCTION ds.jobs_before_insert();

-- Facts that never change, notes that are never cleared, and values that change only together with the state.
CREATE FUNCTION ds.jobs_check_facts() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF (NEW.job_id, NEW.encounter_id, NEW.requester_id, NEW.filing_key, NEW.created_at)
        IS DISTINCT FROM (OLD.job_id, OLD.encounter_id, OLD.requester_id, OLD.filing_key, OLD.created_at) THEN
        PERFORM ds.refuse('immutable');
    END IF;

    IF (OLD.used_record_protected_at IS NOT NULL AND NEW.used_record_protected_at IS NULL)
        OR (OLD.copy_conflict_at IS NOT NULL AND NEW.copy_conflict_at IS NULL) THEN
        PERFORM ds.refuse('immutable');
    END IF;
    -- The first time stays, and a new one is always the database's own clock.
    IF NEW.used_record_protected_at IS NOT NULL THEN
        NEW.used_record_protected_at := coalesce(OLD.used_record_protected_at, now());
    END IF;
    IF NEW.copy_conflict_at IS NOT NULL THEN
        NEW.copy_conflict_at := coalesce(OLD.copy_conflict_at, now());
    END IF;

    IF NEW.state = OLD.state AND (NEW.exact_reason, NEW.first_failed_at, NEW.finished_at)
        IS DISTINCT FROM (OLD.exact_reason, OLD.first_failed_at, OLD.finished_at) THEN
        PERFORM ds.refuse('immutable');
    END IF;

    IF NEW.content_status <> OLD.content_status AND NOT (
        (NEW.content_status = 'lost' AND ds.writing_login() = 'restore' AND OLD.content_status IN ('none', 'stored'))
        OR (NEW.content_status = 'stored' AND ds.writing_login() = 'worker')
        OR (NEW.content_status = 'deleted' AND ds.writing_login() IN ('worker', 'restore')
            AND OLD.content_status = 'stored')) THEN
        PERFORM ds.refuse('text_not_stored');
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER jobs_2_facts BEFORE UPDATE ON ds.jobs
    FOR EACH ROW EXECUTE FUNCTION ds.jobs_check_facts();

-- Runs before jobs_2_facts (triggers run in the order of their names).
-- Fires when a statement sets the state, even to its present value, so "no change" is refused as well.
CREATE FUNCTION ds.jobs_check_move() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM ds.allowed_moves m
        WHERE m.login = ds.writing_login() AND m.from_state = OLD.state AND m.to_state = NEW.state) THEN
        PERFORM ds.refuse('move_not_allowed');
    END IF;

    -- A restore repeats a decision that passed these rules when it was made.
    IF ds.writing_login() <> 'restore' THEN
        IF NEW.state IN ('approved', 'filing') THEN
            IF NEW.content_status <> 'stored' THEN
                PERFORM ds.refuse('text_not_stored');
            END IF;
            IF NEW.used_record_protected_at IS NOT NULL THEN
                PERFORM ds.refuse('note_set');
            END IF;
        END IF;
        IF NEW.state = 'closed' THEN
            IF OLD.first_failed_at IS NULL OR now() - OLD.first_failed_at < interval '30 days' THEN
                PERFORM ds.refuse('too_early');
            END IF;
            PERFORM ds.check_no_hold(OLD.job_id, OLD.last_lift_at);
            IF NEW.copy_conflict_at IS NOT NULL THEN
                PERFORM ds.refuse('copy_conflict');
            END IF;
        END IF;
        NEW.first_failed_at := OLD.first_failed_at;
    END IF;

    -- Also for a job that was never approved here and gets its archived approval in this transaction.
    IF NEW.state IN ('rejected', 'expired', 'cancelled', 'failed')
        AND EXISTS (SELECT 1 FROM ds.approvals a WHERE a.job_id = OLD.job_id) THEN
        PERFORM ds.refuse('approval_without_move');
    END IF;

    NEW.updated_at := now();
    NEW := ds.set_times_and_reason(NEW);
    RETURN NEW;
END
$$;
CREATE TRIGGER jobs_1_move BEFORE UPDATE OF state ON ds.jobs
    FOR EACH ROW EXECUTE FUNCTION ds.jobs_check_move();

-- Rows that belong together, checked at the commit so that the order of the statements does not matter.
CREATE FUNCTION ds.check_complete() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    job ds.jobs;
    is_approved boolean;
BEGIN
    SELECT * INTO job FROM ds.jobs j WHERE j.job_id = NEW.job_id;
    is_approved := EXISTS (SELECT 1 FROM ds.approvals a WHERE a.job_id = job.job_id);
    IF job.state IN ('approved', 'filing', 'filing failed', 'filed', 'filed by hand', 'not needed', 'closed') THEN
        IF NOT is_approved THEN
            PERFORM ds.refuse('approval_missing');
        END IF;
        IF NOT EXISTS (SELECT 1 FROM ds.filings f WHERE f.job_id = job.job_id) THEN
            PERFORM ds.refuse('filing_missing');
        END IF;
    ELSIF is_approved THEN
        PERFORM ds.refuse('approval_without_move');
    END IF;
    IF job.state IN ('filed by hand', 'not needed', 'closed') AND NOT EXISTS (
        SELECT 1 FROM ds.settlements s
        WHERE s.job_id = job.job_id AND s.choice = job.state AND s.decided_at = job.finished_at) THEN
        PERFORM ds.refuse('settlement_missing');
    END IF;
    RETURN NULL;
END
$$;
CREATE CONSTRAINT TRIGGER jobs_complete AFTER INSERT OR UPDATE ON ds.jobs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ds.check_complete();
CREATE CONSTRAINT TRIGGER approvals_complete AFTER INSERT ON ds.approvals
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ds.check_complete();

-- --- Text ---------------------------------------------------------------------------------------------------

-- The worker writes version 1 while drafting; the API writes later versions while the draft is ready.
CREATE FUNCTION ds.versions_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    login constant text := ds.writing_login();
    job ds.jobs;
    latest integer;
BEGIN
    IF login NOT IN ('api', 'worker') OR (login = 'worker') <> (NEW.version = 1) THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'not_permitted';
    END IF;
    SELECT * INTO job FROM ds.jobs j WHERE j.job_id = NEW.job_id FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM ds.refuse('unknown_job');
    END IF;
    SELECT coalesce(max(v.version), 0) INTO latest FROM ds.summary_versions v WHERE v.job_id = NEW.job_id;
    IF NEW.version <> latest + 1
        OR job.state <> CASE WHEN NEW.version = 1 THEN 'drafting' ELSE 'draft ready' END THEN
        PERFORM ds.refuse('version_order');
    END IF;
    NEW.created_at := now();
    IF NEW.version = 1 THEN
        UPDATE ds.jobs SET content_status = 'stored' WHERE job_id = NEW.job_id;
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER versions_insert BEFORE INSERT ON ds.summary_versions
    FOR EACH ROW EXECUTE FUNCTION ds.versions_before_insert();

CREATE FUNCTION ds.flags_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF (ds.writing_login() = 'worker') <> (NEW.version = 1) THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'not_permitted';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER flags_insert BEFORE INSERT ON ds.flags
    FOR EACH ROW EXECUTE FUNCTION ds.flags_before_insert();

-- A restore marks a text as lost when the approved version is not in the backup. An older version that is
-- still there must not outlive that, but a hold keeps it: then the restore stops for a person.
CREATE FUNCTION ds.jobs_drop_stale_text() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM ds.summary_versions v WHERE v.job_id = NEW.job_id)
        OR EXISTS (SELECT 1 FROM ds.source_snapshots s WHERE s.job_id = NEW.job_id) THEN
        PERFORM ds.check_no_hold(NEW.job_id, NEW.last_lift_at);
        DELETE FROM ds.flags WHERE job_id = NEW.job_id;
        DELETE FROM ds.summary_versions WHERE job_id = NEW.job_id;
        DELETE FROM ds.source_snapshots WHERE job_id = NEW.job_id;
    END IF;
    RETURN NULL;
END
$$;
CREATE TRIGGER jobs_text_lost AFTER UPDATE OF content_status ON ds.jobs
    FOR EACH ROW WHEN (NEW.content_status = 'lost' AND OLD.content_status <> 'lost')
    EXECUTE FUNCTION ds.jobs_drop_stale_text();

-- The retention routine: the only way to delete clinical text. Holds and the 12 hours apply to every login.
-- It also deletes the source records of a job that ended before it had a draft. False if there was nothing.
CREATE FUNCTION ds.delete_content(p_job_id text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    job ds.jobs;
    snapshots bigint;
BEGIN
    SELECT * INTO job FROM ds.jobs j WHERE j.job_id = p_job_id FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM ds.refuse('unknown_job');
    END IF;
    IF job.finished_at IS NULL THEN
        PERFORM ds.refuse('not_finished');
    END IF;
    IF now() - job.finished_at < interval '30 days' THEN
        PERFORM ds.refuse('too_early');
    END IF;
    PERFORM ds.check_no_hold(job.job_id, job.last_lift_at);

    DELETE FROM ds.source_snapshots WHERE job_id = p_job_id;
    GET DIAGNOSTICS snapshots = ROW_COUNT;
    IF job.content_status <> 'stored' THEN
        RETURN snapshots > 0;
    END IF;
    DELETE FROM ds.flags WHERE job_id = p_job_id;
    DELETE FROM ds.summary_versions WHERE job_id = p_job_id;
    UPDATE ds.jobs SET content_status = 'deleted' WHERE job_id = p_job_id;
    RETURN true;
END
$$;

-- --- Approval and filing --------------------------------------------------------------------------------------

CREATE FUNCTION ds.approvals_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    job ds.jobs;
    latest ds.summary_versions;
BEGIN
    SELECT * INTO job FROM ds.jobs j WHERE j.job_id = NEW.job_id FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM ds.refuse('unknown_job');
    END IF;
    IF EXISTS (SELECT 1 FROM ds.approvals a WHERE a.job_id = NEW.job_id) THEN
        PERFORM ds.refuse('approval_exists');
    END IF;
    IF job.state IN ('rejected', 'expired', 'cancelled') THEN -- a failed job may still move on in this transaction
        PERFORM ds.refuse('approval_without_move');
    END IF;
    IF (NEW.encounter_id, NEW.filing_key) IS DISTINCT FROM (job.encounter_id, job.filing_key) THEN
        PERFORM ds.refuse('approval_mismatch');
    END IF;
    IF ds.writing_login() <> 'restore' THEN
        IF job.used_record_protected_at IS NOT NULL THEN
            PERFORM ds.refuse('note_set');
        END IF;
        SELECT * INTO latest FROM ds.summary_versions v WHERE v.job_id = NEW.job_id ORDER BY v.version DESC LIMIT 1;
        IF (NEW.version, NEW.content_hash) IS DISTINCT FROM (latest.version, latest.content_hash) THEN
            PERFORM ds.refuse('approval_mismatch');
        END IF;
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER approvals_insert BEFORE INSERT ON ds.approvals
    FOR EACH ROW EXECUTE FUNCTION ds.approvals_before_insert();

CREATE FUNCTION ds.filings_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM ds.approvals a WHERE a.job_id = NEW.job_id) THEN
        PERFORM ds.refuse('approval_missing');
    END IF;
    IF EXISTS (SELECT 1 FROM ds.filings f WHERE f.job_id = NEW.job_id) THEN
        PERFORM ds.refuse('filing_exists');
    END IF;
    NEW.created_at := now();
    RETURN NEW;
END
$$;
CREATE TRIGGER filings_insert BEFORE INSERT ON ds.filings
    FOR EACH ROW EXECUTE FUNCTION ds.filings_before_insert();

-- Locks the job, so a note cannot be set between this check and the attempt.
CREATE FUNCTION ds.attempts_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    job ds.jobs;
BEGIN
    SELECT * INTO job FROM ds.jobs j WHERE j.job_id = NEW.job_id FOR UPDATE;
    IF job.used_record_protected_at IS NOT NULL THEN
        PERFORM ds.refuse('note_set');
    END IF;
    IF job.state IS DISTINCT FROM 'filing' THEN
        PERFORM ds.refuse('not_filing');
    END IF;
    SELECT coalesce(max(a.attempt), 0) + 1 INTO NEW.attempt FROM ds.filing_attempts a WHERE a.job_id = NEW.job_id;
    NEW.started_at := now();
    NEW.ended_at := NULL;
    NEW.result := NULL;
    RETURN NEW;
END
$$;
CREATE TRIGGER attempts_insert BEFORE INSERT ON ds.filing_attempts
    FOR EACH ROW EXECUTE FUNCTION ds.attempts_before_insert();

-- --- Settlements and holds --------------------------------------------------------------------------------------

CREATE FUNCTION ds.settlements_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    login constant text := ds.writing_login();
BEGIN
    IF (NEW.choice = 'closed') <> (NEW.decided_by IS NULL) THEN
        PERFORM ds.refuse('settlement_kind');
    END IF;
    IF login <> 'restore' AND login <> CASE WHEN NEW.choice = 'closed' THEN 'worker' ELSE 'api' END THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'not_permitted';
    END IF;
    NEW.decided_at := ds.time_of(NEW.decided_at);
    RETURN NEW;
END
$$;
CREATE TRIGGER settlements_insert BEFORE INSERT ON ds.settlements
    FOR EACH ROW EXECUTE FUNCTION ds.settlements_before_insert();

-- Locks the job, so a hold and a close or a deletion cannot pass each other.
CREATE FUNCTION ds.holds_before_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM 1 FROM ds.jobs j WHERE j.job_id = NEW.job_id FOR UPDATE;
    IF TG_OP = 'INSERT' THEN
        IF EXISTS (SELECT 1 FROM ds.legal_holds h WHERE h.hold_id = NEW.hold_id) THEN
            PERFORM ds.refuse('hold_exists');
        END IF;
        IF num_nonnulls(NEW.lift_reason, NEW.lifted_by, NEW.lifted_at) > 0 AND ds.writing_login() <> 'restore' THEN
            RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'not_permitted';
        END IF;
        NEW.placed_at := ds.time_of(NEW.placed_at);
    ELSE
        IF OLD.lifted_at IS NOT NULL THEN
            PERFORM ds.refuse('hold_ended');
        END IF;
        IF (NEW.hold_id, NEW.job_id, NEW.reason, NEW.placed_by, NEW.placed_at)
            IS DISTINCT FROM (OLD.hold_id, OLD.job_id, OLD.reason, OLD.placed_by, OLD.placed_at) THEN
            PERFORM ds.refuse('immutable');
        END IF;
    END IF;
    IF NEW.lifted_by IS NOT NULL THEN
        NEW.lifted_at := ds.time_of(NEW.lifted_at);
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER holds_write BEFORE INSERT OR UPDATE ON ds.legal_holds
    FOR EACH ROW EXECUTE FUNCTION ds.holds_before_write();

CREATE FUNCTION ds.holds_keep_last_lift() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE ds.jobs SET last_lift_at = greatest(last_lift_at, NEW.lifted_at) WHERE job_id = NEW.job_id;
    RETURN NULL;
END
$$;
CREATE TRIGGER holds_lifted AFTER INSERT OR UPDATE ON ds.legal_holds
    FOR EACH ROW WHEN (NEW.lifted_at IS NOT NULL) EXECUTE FUNCTION ds.holds_keep_last_lift();

-- --- Audit ----------------------------------------------------------------------------------------------------

-- Login, time and general reason come from here. Whatever the caller gave is replaced.
CREATE FUNCTION ds.audit_before_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    reason_kind constant text := CASE WHEN NEW.result = 'refused' THEN 'refusal' ELSE 'failure' END;
BEGIN
    NEW.login := ds.writing_login();
    NEW.occurred_at := now();
    NEW.general_reason := NULL;
    IF NEW.exact_reason IS NOT NULL THEN
        SELECT r.general_reason INTO NEW.general_reason
        FROM ds.reasons r WHERE r.kind = reason_kind AND r.exact_reason = NEW.exact_reason;
    END IF;
    IF NEW.general_reason IS NULL AND (NEW.exact_reason IS NOT NULL OR NEW.result = 'refused') THEN
        PERFORM ds.refuse('reason');
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER audit_insert BEFORE INSERT ON ds.audit_events
    FOR EACH ROW EXECUTE FUNCTION ds.audit_before_insert();

-- Not even the owner changes these rows by accident.
CREATE FUNCTION ds.refuse_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM ds.refuse('append_only');
    RETURN NULL;
END
$$;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON ds.audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION ds.refuse_change();
CREATE TRIGGER provenance_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON ds.provenance
    FOR EACH STATEMENT EXECUTE FUNCTION ds.refuse_change();
CREATE TRIGGER approvals_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON ds.approvals
    FOR EACH STATEMENT EXECUTE FUNCTION ds.refuse_change();
CREATE TRIGGER versions_no_update BEFORE UPDATE OR TRUNCATE ON ds.summary_versions
    FOR EACH STATEMENT EXECUTE FUNCTION ds.refuse_change();
