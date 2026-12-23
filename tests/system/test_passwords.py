"""Tests of the password rules and of the lockout after wrong passwords."""

from collections.abc import Iterator

import psycopg
import pytest

from tests.system.pod import Pod

USER = "paul_martin"
INITIAL_PASSWORD = "initial-password"
NEW_PASSWORD = "8-chars!"
MAX_WRONG_PASSWORDS = 10


@pytest.fixture(params=["developer", "viewer"])
def new_user(pod: Pod, request: pytest.FixtureRequest) -> Iterator[str]:
    """Create a user who has not changed the initial password yet."""
    result = pod.psql(
        f"CREATE ROLE {USER} LOGIN IN ROLE {request.param}"
        f" PASSWORD '{INITIAL_PASSWORD}'"
    )
    assert result.returncode == 0, result.stderr
    yield USER
    pod.psql(f"DROP ROLE {USER}")


def _change_password(connection: psycopg.Connection, password: str) -> None:
    """Change the password of `USER`, as `pgmesh-help.txt` describes."""
    connection.execute("SET ROLE NONE")
    connection.execute(f"ALTER ROLE {USER} PASSWORD '{password}'")


def test_shall_refuse_queries_until_the_initial_password_is_changed(connect, new_user):
    connection = connect(new_user, password=INITIAL_PASSWORD)
    with pytest.raises(psycopg.Error, match="must change your password"):
        connection.execute("SELECT 1")
    _change_password(connection, NEW_PASSWORD)
    connect(new_user, password=NEW_PASSWORD).execute("SELECT 1")


def test_shall_refuse_the_initial_password_as_new_password(connect, new_user):
    connection = connect(new_user, password=INITIAL_PASSWORD)
    with pytest.raises(psycopg.Error, match="password reuse policy"):
        _change_password(connection, INITIAL_PASSWORD)


def test_shall_refuse_the_initial_password_after_a_rejected_one(connect, new_user):
    connection = connect(new_user, password=INITIAL_PASSWORD)
    with pytest.raises(psycopg.Error, match="password length"):
        _change_password(connection, "7-chars")
    with pytest.raises(psycopg.Error, match="password reuse policy"):
        _change_password(connection, INITIAL_PASSWORD)


def test_shall_refuse_a_password_with_fewer_than_8_characters(connect, new_user):
    connection = connect(new_user, password=INITIAL_PASSWORD)
    with pytest.raises(psycopg.Error, match="password length"):
        _change_password(connection, "7-chars")


def test_shall_refuse_a_hashed_password_as_its_length_is_unknown(connect, new_user):
    connection = connect(new_user, password=INITIAL_PASSWORD)
    hashed = connection.pgconn.encrypt_password(b"short", USER.encode())
    with pytest.raises(psycopg.Error, match="not a plain text"):
        _change_password(connection, hashed.decode())


def test_shall_lock_a_user_after_10_wrong_passwords(connect, new_user):
    def enter_wrong_passwords(count: int) -> None:
        for _ in range(count):
            with pytest.raises(psycopg.OperationalError):
                connect(new_user, password="wrong")

    enter_wrong_passwords(MAX_WRONG_PASSWORDS - 1)
    connect(new_user, password=INITIAL_PASSWORD)
    enter_wrong_passwords(MAX_WRONG_PASSWORDS)
    with pytest.raises(psycopg.OperationalError, match="has been banned"):
        connect(new_user, password=INITIAL_PASSWORD)


def test_wrong_passwords_from_the_network_shall_not_lock_pgmesh(
    pod, connect, passwords
):
    for role in ("postgres", "sqlmesh"):
        for _ in range(MAX_WRONG_PASSWORDS):
            with pytest.raises(psycopg.OperationalError):
                connect(role, password="wrong")
    assert pod.psql("SELECT").returncode == 0
    assert pod.engine_can_log_in(passwords["sqlmesh"])
