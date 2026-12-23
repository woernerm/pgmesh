-- -----------------------
--  Create Event Triggers
-- -----------------------

-- Let `viewer` read new schemas of the `prod` environment. SQLMesh's own schemas start
-- with `sqlmesh`, and the schemas of other environments contain `__`.
CREATE OR REPLACE FUNCTION pgmesh_grant_viewer() RETURNS event_trigger
LANGUAGE plpgsql AS $$
DECLARE
    prod_schema name;
BEGIN
    FOR prod_schema IN
        SELECT nspname
        FROM pg_event_trigger_ddl_commands()
        JOIN pg_namespace ON pg_namespace.oid = objid
        WHERE object_type = 'schema'
            AND nspowner = 'sqlmesh'::regrole
            AND nspname NOT LIKE 'sqlmesh%'
            AND strpos(nspname, '__') = 0
    LOOP
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO viewer', prod_schema);
    END LOOP;
END
$$;
DROP EVENT TRIGGER IF EXISTS pgmesh_grant_viewer;
CREATE EVENT TRIGGER pgmesh_grant_viewer ON ddl_command_end
    WHEN TAG IN ('CREATE SCHEMA')
    EXECUTE FUNCTION pgmesh_grant_viewer();

-- Let members of `developer` work as `sqlmesh`, so that they can run `sqlmesh plan`.
-- `pg_has_role()` is true for superusers as well, so they are excluded.
CREATE OR REPLACE FUNCTION pgmesh_developer_as_sqlmesh() RETURNS event_trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF pg_has_role('developer', 'MEMBER')
        AND NOT current_setting('is_superuser')::boolean THEN
        -- psql's `\password` would change the password of `sqlmesh`, so that the engine
        -- could not log in. It sends a hashed password, which credcheck then rejects.
        SET credcheck.encrypted_password_allowed = off;
        SET ROLE sqlmesh;
    END IF;
END
$$;
GRANT SET ON PARAMETER credcheck.encrypted_password_allowed TO developer;
DROP EVENT TRIGGER IF EXISTS pgmesh_developer_as_sqlmesh;
CREATE EVENT TRIGGER pgmesh_developer_as_sqlmesh ON login
    EXECUTE FUNCTION pgmesh_developer_as_sqlmesh();
