-- ---------------------------------
--  Create Roles and Grant Privileges
-- ---------------------------------

\getenv database PGDATABASE

SELECT format('CREATE ROLE %I', role)
FROM unnest(ARRAY['sqlmesh', 'viewer', 'developer', 'requires_certificate']) AS role
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role) \gexec

-- Avoid that developers create a fake `postgres` schema.
ALTER ROLE postgres SET search_path = public;

ALTER ROLE sqlmesh LOGIN;
GRANT CREATE ON DATABASE :"database" TO sqlmesh;
-- pgmesh 0.2.0 and older granted this role. With it, developers can read the new
-- password of another user in `pg_stat_activity`.
SELECT 'REVOKE pg_read_all_stats FROM sqlmesh'
WHERE pg_has_role('sqlmesh', 'pg_read_all_stats', 'MEMBER') \gexec
-- The engine stays connected between its runs.
ALTER ROLE sqlmesh SET idle_session_timeout = 0;
-- SQLMesh may keep a transaction open while a Python model runs.
ALTER ROLE sqlmesh SET idle_in_transaction_session_timeout = 0;

-- Reading also needs `USAGE` on the schema, which `pgmesh_grant_viewer` grants.
ALTER ROLE viewer NOLOGIN;
ALTER DEFAULT PRIVILEGES FOR ROLE sqlmesh GRANT SELECT ON TABLES TO viewer;

-- `pgmesh_developer_as_sqlmesh` switches members to `sqlmesh` at login.
ALTER ROLE developer NOLOGIN;
GRANT sqlmesh TO developer;
