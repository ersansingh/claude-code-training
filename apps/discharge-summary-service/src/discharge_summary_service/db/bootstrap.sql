-- Run once per server and database by an administrator, before the first migration. Safe to run again.
-- Creates the four roles without the right to sign in and without a password.
-- Whoever operates the database then enables ds_api, ds_worker and ds_migration with their own secrets.
-- ds_restore stays disabled: a person enables it for a restore and disables it afterwards.
-- Implements: T-210, SC-21, SC-30

DO $$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['ds_api', 'ds_worker', 'ds_migration', 'ds_restore'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format(
                'CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT',
                role_name);
        END IF;
    END LOOP;

    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ds_api, ds_worker, ds_migration, ds_restore', current_database());
    EXECUTE format('GRANT CREATE ON DATABASE %I TO ds_migration', current_database());
END
$$;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
