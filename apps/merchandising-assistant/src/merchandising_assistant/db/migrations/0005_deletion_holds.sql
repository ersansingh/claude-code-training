-- Implements: T-136, NFR-09, FR-DQ-02, SC-20, SC-24
-- Forward only: grants are added, nothing else changes.

-- The deletion job reads what the worker has seen, so that a rewrite keeps a file's state and
-- order, and moves a blocked load to the rewritten content so that the hold stays in force.
GRANT SELECT, INSERT, UPDATE ON ops.raw_seen TO ma_deletion;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.blocked_load TO ma_deletion;
