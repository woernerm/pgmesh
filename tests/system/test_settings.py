"""Tests of the PostgreSQL settings, extensions and log."""

import re
import secrets
import subprocess
import time
from collections.abc import Iterator

import psycopg
import pytest

from tests.system.pod import CONTAINER, DATA_DIR, ENGINE, Pod

LOG_TIMEOUT_S = 10
# The engine opens this session when it starts. `sqlmesh run` opens short ones later.
ENGINE_SESSION = (
    "SELECT pid FROM pg_stat_activity WHERE usename = 'sqlmesh'"
    " ORDER BY backend_start LIMIT 1"
)


def _logs(container: str = CONTAINER) -> str:
    """Return the stdout and stderr of `container`."""
    logs = subprocess.run(
        ["podman", "logs", container], check=False, capture_output=True, text=True
    )
    return logs.stdout + logs.stderr


@pytest.fixture
def short_session_timeout(pod: Pod) -> Iterator[None]:
    """Shorten the session timeout from 12 hours to 2 seconds during a test."""

    def change_job(schedule: str, old_timeout: str, new_timeout: str) -> None:
        pod.psql(
            f"SELECT cron.alter_job(jobid, '{schedule}',"
            f" replace(command, '{old_timeout}', '{new_timeout}'))"
            " FROM cron.job WHERE jobname = 'pgmesh_session_timeout'"
        )

    change_job("1 seconds", "12 hours", "2 seconds")
    yield
    change_job("*/10 * * * *", "2 seconds", "12 hours")


@pytest.fixture
def short_idle_timeouts(pod: Pod) -> Iterator[None]:
    """Shorten the idle timeouts to 1 second during a test."""
    settings = ("idle_session_timeout", "idle_in_transaction_session_timeout")
    for setting in settings:
        # Otherwise, the tests would also pass if pgmesh set no idle timeout.
        assert pod.psql(f"SHOW {setting}").stdout.strip() != "0", setting
        pod.psql(f"ALTER SYSTEM SET {setting} = '1s'; SELECT pg_reload_conf()")
    yield
    for setting in settings:
        pod.psql(f"ALTER SYSTEM RESET {setting}; SELECT pg_reload_conf()")


def test_database_shall_sort_text_with_the_builtin_locale(pod):
    result = pod.psql(
        "SELECT datlocprovider, datlocale FROM pg_database"
        " WHERE datname = current_database()"
    )
    assert result.stdout.strip() == "b|C.UTF-8"


def test_shall_preload_the_extensions(pod):
    result = pod.psql("SHOW shared_preload_libraries")
    expected = "pg_stat_statements, auto_explain, pg_cron, credcheck, pgaudit"
    assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("auto_explain.log_min_duration", "5s"),
        ("auto_explain.log_analyze", "on"),
        ("auto_explain.log_buffers", "on"),
        ("auto_explain.log_format", "json"),
        ("auto_explain.sample_rate", "0.1"),
        ("pg_stat_statements.track_utility", "off"),
    ],
)
def test_shall_configure_the_extensions(pod, setting, value):
    assert pod.psql(f"SHOW {setting}").stdout.strip() == value


def test_shall_run_the_init_script_beside_custom_env(pod):
    # `CUSTOM_SQL` in conftest.py sets this value.
    assert pod.psql("SHOW pg_stat_statements.max").stdout.strip() == "1000"


def test_pg_cron_shall_run_scheduled_jobs(pod):
    pod.psql(
        "CREATE TABLE cron_runs (ran_at timestamptz);"
        "SELECT cron.schedule('every second', '1 seconds',"
        " 'INSERT INTO cron_runs VALUES (now())')"
    )
    while pod.psql("SELECT count(*) FROM cron_runs").stdout.strip() == "0":
        time.sleep(0.5)


def test_shall_end_all_sessions_except_that_of_the_engine_after_12_hours(
    pod, connect, developer, viewer, short_session_timeout
):
    while not (engine_session := pod.psql(ENGINE_SESSION).stdout):
        time.sleep(0.5)
    for user in (developer, viewer):
        with pytest.raises(psycopg.errors.AdminShutdown):
            connect(user).execute("SELECT pg_sleep(30)")
    assert pod.psql(ENGINE_SESSION).stdout == engine_session


def test_shall_disconnect_inactive_users(
    connect, developer, viewer, short_idle_timeouts
):
    sessions = [connect(user) for user in (developer, viewer)]
    time.sleep(2)
    for session in sessions:
        with pytest.raises(psycopg.errors.IdleSessionTimeout):
            session.execute("SELECT")


def test_shall_disconnect_inactive_users_with_an_open_transaction(
    connect, developer, viewer, short_idle_timeouts
):
    sessions = [connect(user) for user in (developer, viewer)]
    for session in sessions:
        session.execute("BEGIN")
    time.sleep(2)
    for session in sessions:
        with pytest.raises(psycopg.errors.IdleInTransactionSessionTimeout):
            session.execute("SELECT")


def test_shall_keep_password_statements_out_of_the_query_statistics(pod, developer):
    password = secrets.token_hex(16)
    pod.psql(f"BEGIN; ALTER ROLE {developer} PASSWORD '{password}'; ROLLBACK")
    assert password not in pod.psql("SELECT query FROM pg_stat_statements").stdout


def test_shall_keep_passwords_out_of_the_log_and_the_data_volume(pod, passwords):
    logs = _logs() + _logs(ENGINE)
    for role, password in passwords.items():
        assert password not in logs, role
        result = pod.exec("grep", "--recursive", "--fixed-strings", password, DATA_DIR)
        # grep exits with 1 if it finds nothing, and with 2 on an error.
        assert result.returncode == 1, role


def test_shall_log_successful_logins(connect, developer):
    process_id = connect(developer).info.backend_pid
    login = rf"^\[{process_id}\] .*connection authorized: user={developer} "
    # The log may receive the line shortly after the login.
    deadline_s = time.monotonic() + LOG_TIMEOUT_S
    while not re.search(login, _logs(), flags=re.MULTILINE):
        assert time.monotonic() < deadline_s, "The log does not contain the login."
        time.sleep(0.5)


def test_shall_log_which_developer_changed_a_schema(connect, developer):
    connect(developer).execute("CREATE SCHEMA audited")
    change = rf"^\[\d+\] {developer}@.*AUDIT: .*CREATE SCHEMA audited"
    deadline_s = time.monotonic() + LOG_TIMEOUT_S
    while not re.search(change, _logs(), flags=re.MULTILINE):
        assert time.monotonic() < deadline_s, "The log does not contain the change."
        time.sleep(0.5)


def test_shall_log_without_a_timestamp(pod):
    ready = r"^\[\d+\] LOG:  database system is ready to accept connections$"
    assert re.search(ready, _logs(), flags=re.MULTILINE)
