-- Implements: T-104, SC-23, SC-24, NFR-10
-- Group roles without login. Each workload's login is made a member of one of them.
DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['ma_web', 'ma_worker', 'ma_retention'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
        END IF;
    END LOOP;
END $$;

REVOKE ALL ON SCHEMA ops, staged, quarantine, subject, curated, lineage, audit, web FROM PUBLIC;

-- Web: reads published data, adds audit records and work requests, never writes curated.
GRANT USAGE ON SCHEMA ops, curated, lineage, audit, web TO ma_web;
GRANT SELECT ON ops.publication, ops.watermark TO ma_web;
GRANT SELECT, INSERT ON ops.work_request TO ma_web;
GRANT SELECT ON ALL TABLES IN SCHEMA curated TO ma_web;
GRANT SELECT ON lineage.column_lineage TO ma_web;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA audit TO ma_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA web TO ma_web;

-- Worker: runs the pipeline. No access to audit or web.
GRANT USAGE ON SCHEMA ops, staged, quarantine, subject, curated, lineage TO ma_worker;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA ops, quarantine, curated, lineage TO ma_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA staged TO ma_worker;
GRANT SELECT, INSERT ON subject.subject_index TO ma_worker;
GRANT USAGE ON SEQUENCE ops.publish_id_seq TO ma_worker;

-- Retention: the only role that may delete audit rows.
GRANT USAGE ON SCHEMA audit TO ma_retention;
GRANT SELECT, DELETE ON ALL TABLES IN SCHEMA audit TO ma_retention;

-- Grants alone do not stop a table owner, so triggers block changes as well.
CREATE FUNCTION audit.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND pg_has_role(current_user, 'ma_retention', 'MEMBER') THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'audit records cannot be changed';
END $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['answer', 'access_denial', 'review_action'] LOOP
        EXECUTE format(
            'CREATE TRIGGER refuse_change BEFORE UPDATE OR DELETE ON audit.%I '
            'FOR EACH ROW EXECUTE FUNCTION audit.refuse_change()', t);
    END LOOP;
END $$;
