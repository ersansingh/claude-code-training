-- Implements: T-128, T-129, T-130, T-131, T-136, T-137, SC-02, SC-23, SC-24, ADR-13
-- Forward only and backward compatible: columns and tables are added, grants are narrowed or added.

ALTER TABLE ops.work_request
    ADD COLUMN payload jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN result jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN completed_at timestamptz,
    ADD COLUMN reason text;
CREATE INDEX work_request_open ON ops.work_request (kind, status, created_at);

CREATE TABLE ops.raw_rewrite (
    object_key text NOT NULL, old_sha256 text NOT NULL, new_sha256 text NOT NULL, request_id text NOT NULL,
    rewritten_at timestamptz NOT NULL, PRIMARY KEY (object_key, old_sha256));

-- session_id holds the SHA-256 of the cookie's session ID, never the ID itself.
ALTER TABLE web.session
    ADD COLUMN roles text[] NOT NULL DEFAULT '{}',
    ADD COLUMN csrf_token text NOT NULL DEFAULT '',
    ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN last_seen timestamptz NOT NULL DEFAULT now();
CREATE TABLE web.login (
    state_hash text PRIMARY KEY, nonce text NOT NULL, verifier text NOT NULL, created_at timestamptz NOT NULL);

-- Feedback is append-only, like the rest of audit: the newest entry is the current one.
ALTER TABLE audit.feedback DROP CONSTRAINT feedback_pkey;
ALTER TABLE audit.feedback ADD COLUMN feedback_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;
CREATE INDEX feedback_answer ON audit.feedback (answer_id, feedback_id DESC);
CREATE INDEX answer_history ON audit.answer (user_subject, created_at DESC, answer_id DESC);
CREATE INDEX answer_recent ON audit.answer (created_at DESC, answer_id DESC);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ma_deletion') THEN
        CREATE ROLE ma_deletion NOLOGIN;
    END IF;
END $$;

-- Web: may read the review queues, never change them. No staged, subject or raw access.
GRANT USAGE ON SCHEMA quarantine TO ma_web;
GRANT SELECT ON quarantine.item, quarantine.correction, quarantine.match_queue, ops.blocked_load TO ma_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON web.login TO ma_web;
-- Deletion requests are recorded by the operator command only.
REVOKE INSERT ON audit.deletion_request FROM ma_web;

-- Worker: the trace broker re-reads the stored query of one answer. Read only.
GRANT USAGE ON SCHEMA audit TO ma_worker;
GRANT SELECT ON audit.answer TO ma_worker;
GRANT SELECT ON ops.raw_rewrite TO ma_worker;

-- Maintenance jobs (retention, digest, sampling, reports).
GRANT USAGE ON SCHEMA ops, staged, quarantine, curated, web TO ma_retention;
GRANT SELECT, DELETE ON staged.row, quarantine.item, quarantine.correction, web.session, web.login,
    web.rate_counter TO ma_retention;
GRANT SELECT ON quarantine.match_queue, ops.gate_result, ops.run, ops.publication TO ma_retention;
GRANT SELECT ON ALL TABLES IN SCHEMA curated TO ma_retention;

-- Deletion job: run by an operator after a second person approves.
GRANT USAGE ON SCHEMA ops, subject, audit TO ma_deletion;
GRANT SELECT ON subject.subject_index TO ma_deletion;
GRANT SELECT, INSERT ON ops.raw_object, ops.raw_rewrite TO ma_deletion;
GRANT SELECT, INSERT, UPDATE ON audit.deletion_request TO ma_deletion;
