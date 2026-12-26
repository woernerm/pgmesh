"""Tests of the roles and their privileges."""

import psycopg
import pytest


def test_postgres_shall_look_up_names_in_public_only(pod):
    assert pod.psql("SHOW search_path").stdout.strip() == "public"


@pytest.mark.parametrize("role", ["sqlmesh", "viewer", "developer"])
def test_shall_let_only_postgres_create_objects_in_public(pod, role):
    result = pod.psql(f"SET ROLE {role}; CREATE TABLE public.{role}_table ()")
    assert "permission denied for schema public" in result.stderr


def test_developer_shall_work_as_sqlmesh_after_login(connect, developer):
    cursor = connect(developer).cursor()
    cursor.execute("SELECT session_user, current_user")
    assert cursor.fetchone() == (developer, "sqlmesh")


def test_developer_shall_not_see_the_queries_of_another_user(
    connect, developer, viewer
):
    # A new password would be visible in the same way.
    connect(viewer).execute("SELECT 1")
    cursor = connect(developer).cursor()
    cursor.execute(f"SELECT query FROM pg_stat_activity WHERE usename = '{viewer}'")
    assert set(cursor.fetchall()) == {("<insufficient privilege>",)}


def test_viewer_shall_read_new_schemas_of_the_prod_environment(
    connect, developer, viewer
):
    connect(developer).cursor().execute(
        "CREATE SCHEMA prod_schema; CREATE VIEW prod_schema.model AS SELECT 1 AS id"
    )
    cursor = connect(viewer).cursor()
    cursor.execute("SELECT id FROM prod_schema.model")
    assert cursor.fetchall() == [(1,)]


@pytest.mark.parametrize(
    "schema", ["sqlmesh_state", "sqlmesh__dev_schema", "dev_schema__dev"]
)
def test_viewer_shall_not_read_other_schemas_of_sqlmesh(
    connect, developer, viewer, schema
):
    connect(developer).cursor().execute(
        f"CREATE SCHEMA {schema}; CREATE TABLE {schema}.model AS SELECT 1 AS id"
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        connect(viewer).cursor().execute(f"SELECT id FROM {schema}.model")


def test_viewer_shall_not_read_schemas_of_other_owners(pod, connect, viewer):
    pod.psql(
        "CREATE SCHEMA postgres_schema;"
        "CREATE TABLE postgres_schema.model AS SELECT 1 AS id;"
        "GRANT SELECT ON postgres_schema.model TO viewer"
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        connect(viewer).cursor().execute("SELECT id FROM postgres_schema.model")
