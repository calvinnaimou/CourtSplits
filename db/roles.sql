-- The API's read-only database role (design doc §4.3.7, revision 3 L5).
--
-- Run once, AFTER db/schema.sql, connected as the role that owns the tables:
--   psql "$PIPELINE_DATABASE_URL" -f db/roles.sql
-- then set the password interactively (only a hash is sent, so it never
-- appears in this file, your shell history or the server log):
--   psql "$PIPELINE_DATABASE_URL" -c '\password courtsplits_api'
--
-- Created here in SQL, NOT in the Neon Console: Console-created roles are
-- made members of neon_superuser, which would give the API far more than
-- read access. This role gets no memberships at all.
-- Safe to re-run: the role is only created if it doesn't exist yet.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'courtsplits_api') THEN
        CREATE ROLE courtsplits_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOREPLICATION NOBYPASSRLS NOINHERIT;
    END IF;
END
$$;

-- No CREATE anywhere in public, for this role or anyone else by default.
REVOKE ALL ON SCHEMA public FROM courtsplits_api;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO courtsplits_api;

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO courtsplits_api', current_database());
END
$$;

-- Exactly the five tables the API reads. Not refresh_runs or request_log.
-- No default privileges: a table added later isn't readable unless granted.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM courtsplits_api;
GRANT SELECT ON player_boxscore, player_dnp, team_boxscore, dataset_meta, refresh_state
    TO courtsplits_api;

-- Second guard only (a session can turn it off); the grants above are the
-- real control.
ALTER ROLE courtsplits_api SET default_transaction_read_only = on;
