-- Rights of each login. Nothing is granted to PUBLIC, and nobody but the owner may delete or truncate.
-- A new table needs its own grants here and its own rows in the matrix test of T-234.
-- Implements: T-210, SC-21, SC-30, ADR-12

REVOKE ALL ON SCHEMA ds FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA ds FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ds FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE ALL ON FUNCTIONS FROM PUBLIC;
GRANT USAGE ON SCHEMA ds TO ds_api, ds_worker, ds_restore;

-- API
GRANT SELECT, INSERT ON ds.jobs, ds.idempotency_keys, ds.summary_versions, ds.flags, ds.version_receipts,
    ds.approvals, ds.filings, ds.settlements, ds.legal_holds, ds.audit_events, ds.provenance, ds.rate_windows TO ds_api;
GRANT SELECT ON ds.source_snapshots, ds.filing_attempts TO ds_api;
GRANT UPDATE (state, exact_reason, copy_conflict_at, used_record_protected_at) ON ds.jobs TO ds_api;
GRANT UPDATE (lift_reason, lifted_by, lifted_at) ON ds.legal_holds TO ds_api;
GRANT UPDATE (requests) ON ds.rate_windows TO ds_api;

-- Worker
GRANT SELECT ON ds.jobs, ds.approvals, ds.filings, ds.legal_holds TO ds_worker;
GRANT SELECT, INSERT ON ds.source_snapshots, ds.summary_versions, ds.flags, ds.filing_attempts, ds.settlements,
    ds.audit_events, ds.provenance, ds.archive_batches, ds.maintenance_runs TO ds_worker;
GRANT UPDATE (state, exact_reason, copy_conflict_at, used_record_protected_at) ON ds.jobs TO ds_worker;
GRANT UPDATE (ehr_reference) ON ds.filings TO ds_worker;
GRANT UPDATE (ended_at, result) ON ds.filing_attempts TO ds_worker;
GRANT UPDATE (started_at, finished_at, outcome) ON ds.maintenance_runs TO ds_worker;
GRANT EXECUTE ON FUNCTION ds.delete_content(text) TO ds_worker;

-- Restore: no text, no filing attempt, neither note.
GRANT SELECT, INSERT ON ds.jobs, ds.approvals, ds.filings, ds.settlements, ds.legal_holds, ds.audit_events,
    ds.provenance TO ds_restore;
GRANT SELECT ON ds.filing_attempts, ds.archive_batches TO ds_restore;
GRANT SELECT (job_id, version, content_hash) ON ds.summary_versions TO ds_restore;
GRANT UPDATE (state, exact_reason, first_failed_at, finished_at, content_status) ON ds.jobs TO ds_restore;
GRANT UPDATE (lift_reason, lifted_by, lifted_at) ON ds.legal_holds TO ds_restore;
GRANT EXECUTE ON FUNCTION ds.delete_content(text) TO ds_restore;
