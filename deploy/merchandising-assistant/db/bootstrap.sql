-- Implements: T-143, SC-24
-- Run ONCE per environment by a database administrator, as the RDS master user, on the
-- "merchandising" database, before the first sync (psql -v ON_ERROR_STOP=1 -f bootstrap.sql).
-- Group roles carry the grants of the migrations; login roles are what pods authenticate as with
-- IAM (rds_iam: no passwords). The migration Job applies the schema and grants as ma_migrate.
DO $$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['ma_web', 'ma_worker', 'ma_retention', 'ma_deletion'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN', role_name);
        END IF;
    END LOOP;
END
$$;

CREATE ROLE ma_web_login LOGIN IN ROLE ma_web;
CREATE ROLE ma_worker_login LOGIN IN ROLE ma_worker;
CREATE ROLE ma_retention_login LOGIN IN ROLE ma_retention;
CREATE ROLE ma_deletion_login LOGIN IN ROLE ma_deletion;
CREATE ROLE ma_migrate LOGIN;
GRANT rds_iam TO ma_web_login, ma_worker_login, ma_retention_login, ma_deletion_login, ma_migrate;
GRANT CREATE ON DATABASE merchandising TO ma_migrate;
