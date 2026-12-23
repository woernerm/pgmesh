-- -------------------
--  Create Extensions
-- -------------------

-- Only extensions with SQL objects need `CREATE EXTENSION`. `auto_explain` has none, so
-- `shared_preload_libraries` in postgresql.conf is enough.

-- `UPDATE` brings existing databases to the extension versions of the image.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
ALTER EXTENSION pg_stat_statements UPDATE;

CREATE EXTENSION IF NOT EXISTS pg_cron;
ALTER EXTENSION pg_cron UPDATE;

-- PostgreSQL itself only limits idle sessions. The engine stays connected as `sqlmesh`.
SELECT cron.schedule('pgmesh_session_timeout', '*/10 * * * *', $$
    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
    WHERE backend_type = 'client backend' AND usename <> 'sqlmesh'
        AND backend_start < now() - interval '12 hours'
$$) \g /dev/null
