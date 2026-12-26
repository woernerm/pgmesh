-- ---------------------------------
--  Create Roles and Grant Privileges
-- ---------------------------------

\getenv database PGDATABASE

SELECT format('CREATE ROLE %I', role)
FROM unnest(ARRAY['sqlmesh', 'viewer', 'developer', 'requires_certificate']) AS role
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role) \gexec

-- Avoid that developers create a fake `postgres` schema.
ALTER ROLE postgres SET search_path = public;

-- `pg_read_all_stats` lets developers tuning queries see the queries of all roles.
ALTER ROLE sqlmesh LOGIN;
GRANT CREATE ON DATABASE :"database" TO sqlmesh;
GRANT pg_read_all_stats TO sqlmesh;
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
