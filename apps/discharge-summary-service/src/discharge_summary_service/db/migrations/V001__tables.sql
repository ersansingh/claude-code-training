-- Tables, keys and the two reference tables that the rules read.
-- Names of constraints and indexes that stand for a rule are the names in domain/rules.py.
-- Implements: T-210, FR-REQ-02, FR-REQ-03, FR-REQ-04, FR-DRAFT-12, SC-21, SC-46

DO $$
BEGIN
    IF current_user <> 'ds_migration' THEN
        RAISE EXCEPTION 'migrations run as ds_migration, so that it owns the schema';
    END IF;
END
$$;

CREATE SCHEMA ds;

-- What each login may do to the state of a job. Same table as may_move() and may_create() in domain/states.py.
CREATE TABLE ds.allowed_moves (
    login      text NOT NULL,
    from_state text NOT NULL,
    to_state   text NOT NULL,
    PRIMARY KEY (login, from_state, to_state)
);

INSERT INTO ds.allowed_moves (login, from_state, to_state) VALUES
    ('api', 'queued', 'cancelled'),
    ('api', 'queued', 'drafting'),
    ('api', 'queued', 'failed'),
    ('api', 'drafting', 'cancelled'),
    ('api', 'drafting', 'draft ready'),
    ('api', 'drafting', 'failed'),
    ('api', 'draft ready', 'approved'),
    ('api', 'draft ready', 'cancelled'),
    ('api', 'draft ready', 'expired'),
    ('api', 'draft ready', 'rejected'),
    ('api', 'approved', 'filing'),
    ('api', 'filing', 'filed'),
    ('api', 'filing', 'filing failed'),
    ('api', 'filing failed', 'filed'),
    ('api', 'filing failed', 'filed by hand'),
    ('api', 'filing failed', 'filing'),
    ('api', 'filing failed', 'not needed'),
    ('api', 'failed', 'queued'),
    ('worker', 'queued', 'drafting'),
    ('worker', 'queued', 'failed'),
    ('worker', 'drafting', 'draft ready'),
    ('worker', 'drafting', 'failed'),
    ('worker', 'draft ready', 'expired'),
    ('worker', 'approved', 'filed'),
    ('worker', 'approved', 'filing'),
    ('worker', 'approved', 'filing failed'),
    ('worker', 'filing', 'filed'),
    ('worker', 'filing', 'filing failed'),
    ('worker', 'filing failed', 'closed'),
    ('worker', 'filing failed', 'filed');

-- The closed list of the restore login (HLSA 7.3). A job that was approved never becomes rejected, expired,
-- cancelled or failed.
INSERT INTO ds.allowed_moves (login, from_state, to_state)
SELECT 'restore', f, t
FROM unnest(ARRAY['queued', 'drafting', 'draft ready', 'approved', 'filing', 'filing failed', 'failed']) AS f
CROSS JOIN unnest(ARRAY['filing failed', 'filed', 'filed by hand', 'not needed', 'closed', 'rejected', 'expired',
                        'cancelled', 'failed']) AS t
WHERE f <> t
    AND NOT (f IN ('approved', 'filing', 'filing failed') AND t IN ('rejected', 'expired', 'cancelled', 'failed'));

-- Exact reasons and the general one that may leave the database. Same table as domain/reasons.py.
CREATE TABLE ds.reasons (
    kind           text NOT NULL CHECK (kind IN ('failure', 'refusal')),
    exact_reason   text NOT NULL,
    general_reason text NOT NULL,
    for_failed     boolean NOT NULL,
    for_filing     boolean NOT NULL,
    PRIMARY KEY (kind, exact_reason)
);

INSERT INTO ds.reasons (kind, exact_reason, general_reason, for_failed, for_filing) VALUES
    ('failure', 'drafting timed out', 'drafting unavailable', true, false),
    ('failure', 'models unavailable', 'drafting unavailable', true, false),
    ('failure', 'record too large', 'record too large', true, false),
    ('failure', 'source data of another patient', 'source data invalid', true, false),
    ('failure', 'source data invalid', 'source data invalid', true, false),
    ('failure', 'source data unavailable', 'source data unavailable', true, false),
    ('failure', 'draft refused', 'draft not usable', true, false),
    ('failure', 'draft incomplete', 'draft not usable', true, false),
    ('failure', 'draft malformed', 'draft not usable', true, false),
    ('failure', 'requester access ended', 'requester access ended', true, false),
    ('failure', 'internal error', 'internal error', true, true),
    ('failure', 'text lost', 'text lost', true, true),
    ('failure', 'ehr unavailable', 'ehr unavailable', false, true),
    ('failure', 'ehr rejected', 'ehr rejected', false, true),
    ('failure', 'ehr details mismatch', 'filing check failed', false, true),
    ('failure', 'stored text does not match its hash', 'filing check failed', false, true),
    ('failure', 'approval record does not match its hash', 'filing check failed', false, true),
    ('failure', 'used record protected', 'filing check failed', false, true),
    ('failure', 'used record missing', 'filing check failed', false, true),
    ('failure', 'filing result unknown', 'filing result unknown', false, true),
    ('failure', 'ehr copy conflict', 'ehr copy conflict', false, true),
    ('refusal', 'state conflict', 'rule not met', false, false),
    ('refusal', 'summary not available', 'rule not met', false, false),
    ('refusal', 'version not current', 'rule not met', false, false),
    ('refusal', 'version not opened', 'rule not met', false, false),
    ('refusal', 'content hash mismatch', 'rule not met', false, false),
    ('refusal', 'encounter mismatch', 'rule not met', false, false),
    ('refusal', 'flags undecided', 'rule not met', false, false),
    ('refusal', 'source changed', 'rule not met', false, false),
    ('refusal', 'protected record added', 'rule not met', false, false),
    ('refusal', 'used record protected', 'rule not met', false, false),
    ('refusal', 'used record missing', 'rule not met', false, false),
    ('refusal', 'ehr copy conflict', 'rule not met', false, false),
    ('refusal', 'text lost', 'rule not met', false, false),
    ('refusal', 'content deleted', 'rule not met', false, false),
    ('refusal', 'filing replay disabled', 'rule not met', false, false),
    ('refusal', 'replay window closed', 'rule not met', false, false),
    ('refusal', 'newer job exists', 'rule not met', false, false),
    ('refusal', 'legal hold ended', 'rule not met', false, false);

CREATE TABLE ds.jobs (
    job_id                   text PRIMARY KEY CHECK (job_id ~ '^job_[0-9a-f]{32}$'),
    encounter_id             text NOT NULL,
    requester_id             text NOT NULL,
    filing_key               text NOT NULL CHECK (filing_key ~ '^fil_[0-9a-f]{32}$'),
    state                    text NOT NULL CHECK (state IN (
        'queued', 'drafting', 'draft ready', 'approved', 'filing', 'filing failed', 'failed', 'filed by hand',
        'not needed', 'closed', 'filed', 'rejected', 'expired', 'cancelled')),
    trace_id                 text,
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now(),
    draft_deadline_at        timestamptz,
    first_failed_at          timestamptz,
    finished_at              timestamptz, -- the closing time, and the start of the 30 days for the text
    exact_reason             text,
    general_reason           text,
    content_status           text NOT NULL DEFAULT 'none' CHECK (content_status IN ('none', 'stored', 'deleted', 'lost')),
    last_lift_at             timestamptz,
    copy_conflict_at         timestamptz,
    used_record_protected_at timestamptz,
    CONSTRAINT filing_key_taken UNIQUE (filing_key),
    CONSTRAINT jobs_identity UNIQUE (job_id, encounter_id, filing_key)
);

CREATE UNIQUE INDEX open_job ON ds.jobs (encounter_id)
    WHERE state IN ('queued', 'drafting', 'draft ready', 'approved', 'filing', 'filing failed', 'filed', 'filed by hand');
CREATE INDEX jobs_by_state ON ds.jobs (state, updated_at);
CREATE INDEX jobs_by_requester ON ds.jobs (requester_id, created_at DESC);

CREATE TABLE ds.idempotency_keys (
    caller_id   text NOT NULL,
    operation   text NOT NULL,
    key         text NOT NULL,
    body_hash   text NOT NULL,
    key_version integer NOT NULL CHECK (key_version > 0),
    result_ref  text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (caller_id, operation, key)
);

CREATE TABLE ds.source_snapshots (
    job_id    text NOT NULL REFERENCES ds.jobs (job_id),
    record_id text NOT NULL,
    version   text NOT NULL,
    category  text NOT NULL,
    content   jsonb NOT NULL,
    read_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, record_id)
);

CREATE TABLE ds.summary_versions (
    job_id       text NOT NULL REFERENCES ds.jobs (job_id),
    version      integer NOT NULL CHECK (version > 0),
    content      jsonb NOT NULL,
    content_hash text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, version)
);

CREATE TABLE ds.flags (
    job_id  text NOT NULL,
    version integer NOT NULL,
    flag_id text NOT NULL,
    kind    text NOT NULL,
    subject text NOT NULL,
    content jsonb NOT NULL,
    PRIMARY KEY (job_id, version, flag_id),
    FOREIGN KEY (job_id, version) REFERENCES ds.summary_versions (job_id, version)
);

CREATE TABLE ds.version_receipts (
    job_id      text NOT NULL REFERENCES ds.jobs (job_id),
    version     integer NOT NULL,
    receiver_id text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, version, receiver_id)
);

CREATE TABLE ds.approvals (
    job_id         text NOT NULL,
    encounter_id   text NOT NULL,
    filing_key     text NOT NULL,
    version        integer NOT NULL CHECK (version > 0),
    content_hash   text NOT NULL,
    approver_id    text NOT NULL,
    approved_at    timestamptz NOT NULL,
    signed_in_at   timestamptz,
    sign_in_method text,
    token_id       text,
    flags          jsonb NOT NULL,
    changes        jsonb NOT NULL,
    random_value   bytea NOT NULL CHECK (octet_length(random_value) = 32),
    record_hash    text NOT NULL,
    CONSTRAINT approval_exists PRIMARY KEY (job_id),
    CONSTRAINT approval_mismatch FOREIGN KEY (job_id, encounter_id, filing_key)
        REFERENCES ds.jobs (job_id, encounter_id, filing_key)
);

CREATE TABLE ds.filings (
    job_id        text NOT NULL,
    send_until    timestamptz NOT NULL,
    ehr_reference text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT filing_exists PRIMARY KEY (job_id),
    CONSTRAINT approval_missing FOREIGN KEY (job_id) REFERENCES ds.approvals (job_id)
);

CREATE TABLE ds.filing_attempts (
    job_id     text NOT NULL REFERENCES ds.filings (job_id),
    attempt    integer NOT NULL CHECK (attempt > 0),
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at   timestamptz,
    result     text CHECK (result IN ('confirmed', 'refused', 'unknown')),
    PRIMARY KEY (job_id, attempt),
    CHECK ((ended_at IS NULL) = (result IS NULL))
);

CREATE TABLE ds.settlements (
    settlement_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id        text NOT NULL REFERENCES ds.jobs (job_id),
    choice        text NOT NULL CHECK (choice IN ('file again', 'filed by hand', 'not needed', 'closed')),
    decided_by    text,
    reason        text NOT NULL,
    search_result text NOT NULL,
    decided_at    timestamptz NOT NULL,
    CONSTRAINT settlement_kind CHECK ((choice = 'closed') = (decided_by IS NULL))
);
CREATE INDEX settlements_by_job ON ds.settlements (job_id);

CREATE TABLE ds.legal_holds (
    hold_id     text NOT NULL CHECK (hold_id ~ '^hold_[0-9a-f]{32}$'),
    job_id      text NOT NULL REFERENCES ds.jobs (job_id),
    reason      text NOT NULL,
    placed_by   text NOT NULL,
    placed_at   timestamptz NOT NULL,
    lift_reason text,
    lifted_by   text,
    lifted_at   timestamptz,
    CONSTRAINT hold_exists PRIMARY KEY (hold_id),
    CHECK (num_nulls(lift_reason, lifted_by, lifted_at) IN (0, 3)),
    CHECK (lifted_at >= placed_at)
);
CREATE INDEX legal_holds_by_job ON ds.legal_holds (job_id);

CREATE TABLE ds.provenance (
    job_id       text NOT NULL REFERENCES ds.jobs (job_id),
    version      integer NOT NULL,
    manifest_id  text NOT NULL,
    model        text NOT NULL,
    records      jsonb NOT NULL, -- ID and version of every record that was used, no text
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, version)
);

CREATE TABLE ds.audit_events (
    event_id       text PRIMARY KEY,
    job_id         text, -- no foreign key: a refused request may name a job that does not exist
    actor_id       text,
    actor_role     text NOT NULL,
    action         text NOT NULL,
    result         text NOT NULL CHECK (result IN ('succeeded', 'denied', 'refused', 'failed')),
    exact_reason   text,
    general_reason text,
    category       text,
    version        integer,
    content_hash   text,
    record_hash    text,
    hold_id        text,
    archive_entry  text,
    login          text NOT NULL,
    occurred_at    timestamptz NOT NULL
);
CREATE INDEX audit_events_by_job ON ds.audit_events (job_id, occurred_at);

CREATE TABLE ds.archive_batches (
    batch_number  bigint PRIMARY KEY CHECK (batch_number > 0),
    previous_hash text NOT NULL,
    batch_hash    text NOT NULL,
    object_key    text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ds.maintenance_runs (
    task          text PRIMARY KEY,
    started_at    timestamptz NOT NULL,
    finished_at   timestamptz,
    outcome       text
);

CREATE TABLE ds.rate_windows (
    caller_id    text NOT NULL,
    window_start timestamptz NOT NULL,
    requests     integer NOT NULL CHECK (requests > 0),
    PRIMARY KEY (caller_id, window_start)
);
