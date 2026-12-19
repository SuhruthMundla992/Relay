-- A login just for the server, and row-level security on every Relay table. See 012_security.md.
-- Run it once, after 011, as the database's admin (postgres). It all happens, or none of it does.
-- It creates relay_app without a password (NOLOGIN): switching it on is a separate step, so no
-- password ever sits in this file. Tables are named through current_schema(), never "relay.",
-- so the tests' throwaway schemas get the same rules and the real tables are never touched by a test.

BEGIN;

SET LOCAL search_path TO relay;  -- the same folder as 001's tables


-- The server's own login. It can read and write Relay's rows, nothing more: it can't change
-- tables, make logins, read other schemas (like Supabase's auth tables), or skip security.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'relay_app') THEN
        CREATE ROLE relay_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
END $$;

GRANT USAGE ON SCHEMA relay TO relay_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA relay TO relay_app;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA relay TO relay_app;
-- Tables a later migration adds get the same rights (when the admin creates them).
ALTER DEFAULT PRIVILEGES IN SCHEMA relay GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO relay_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA relay GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO relay_app;


-- Row-level security on every table, with one rule: relay_app sees and changes every row.
-- Every other login that isn't the admin (Supabase's anon and authenticated, or anything granted by
-- mistake later) sees no rows at all. The server decides who may see what; this is the safety net.
DO $$
DECLARE
    t record;
BEGIN
    FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = current_schema() AND c.relkind = 'r' LOOP
        EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', current_schema(), t.relname);
        EXECUTE format('DROP POLICY IF EXISTS relay_app_all ON %I.%I', current_schema(), t.relname);
        EXECUTE format('CREATE POLICY relay_app_all ON %I.%I TO relay_app USING (true) WITH CHECK (true)',
                       current_schema(), t.relname);
    END LOOP;
END $$;

COMMIT;
