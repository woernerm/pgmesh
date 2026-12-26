"""Tests of the client certificates that members of `requires_certificate` need."""

import functools
import os
import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest

from tests.system.conftest import (
    PG_DATABASE,
    PG_PORT,
    ROOT,
    _create_certificate,
    _create_member,
)
from tests.system.pod import Pod

USER = "joe_bloggs"
OTHER_USER = "bob_smith"
NO_CA = "basicConstraints=CA:FALSE"
GIT_BASH = "/mnt/c/Program Files/Git/bin/bash.exe"
WINDOWS_FOLDER = '"$APPDATA/postgresql"'
# Python programs that log in and print their role, with the packages that they need.
CLIENTS = dict(
    psycopg=(
        "--with psycopg[binary]",
        """
import psycopg

print(psycopg.connect().execute("SELECT session_user").fetchone()[0])
""",
    ),
    sqlmesh=(
        "--with sqlmesh --with psycopg2-binary",
        """
import os
from sqlmesh.core.config.connection import PostgresConnectionConfig

connection = PostgresConnectionConfig(
    host=os.environ["PGHOST"],
    port=os.environ["PGPORT"],
    database=os.environ["PGDATABASE"],
    user=os.environ["PGUSER"],
    password=os.environ["PGPASSWORD"],
)
print(connection.create_engine_adapter().fetchone("SELECT session_user")[0])
""",
    ),
)
# Includes the download of the packages.
CLIENT_TIMEOUT_S = 300


def _create(folder: Path, role: str, extension: str = NO_CA) -> dict[str, str]:
    """Create a certificate for `role`. Return the options to connect with it."""
    folder.mkdir()
    certificate, key = _create_certificate(folder, role, extension)
    return dict(sslcert=str(certificate), sslkey=str(key))


def _register(
    pod: Pod, role: str, options: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Register the certificate in the connection `options` for `role`."""
    certificate = Path(options["sslcert"]).read_text()
    return pod.exec("pgmesh-add-certificate", role, stdin=certificate)


def _run(shell: list[str], command: str, stdin: str = "", **variables: str) -> str:
    """Run `command` in `shell` with additional environment variables."""
    result = subprocess.run(
        [*shell, command],
        env=os.environ | variables,
        input=stdin,
        check=False,
        capture_output=True,
        text=True,
        timeout=CLIENT_TIMEOUT_S,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def user(pod: Pod, passwords: dict[str, str]) -> Iterator[str]:
    """Create a developer who needs a certificate."""
    _create_member(pod, passwords, USER, "developer")
    pod.psql(f"GRANT requires_certificate TO {USER}")
    yield USER
    pod.psql(f"DROP ROLE {USER}")


@pytest.fixture
def client_certificate(pod: Pod, user: str, tmp_path: Path) -> dict[str, str]:
    """Register a certificate for `user`. Return the options to connect with it."""
    options = _create(tmp_path / "registered", user)
    result = _register(pod, user, options)
    assert result.returncode == 0, result.stderr
    return options


@pytest.fixture
def linux(tmp_path: Path) -> Callable[..., str]:
    """Return a function that runs a command as a Linux user with an empty home."""
    return functools.partial(
        _run,
        ["bash", "-c"],
        HOME=str(tmp_path),
        # Otherwise, uv would download Python and the packages for every test.
        XDG_CACHE_HOME=str(Path.home() / ".cache"),
        XDG_DATA_HOME=str(Path.home() / ".local/share"),
    )


@pytest.fixture
def windows() -> Iterator[Callable[..., str]]:
    """Yield a function that runs a command in Git Bash on the Windows host of WSL.

    libpq always reads the certificate from the folder of the Windows user. So the test
    needs this folder, and removes it afterwards.
    """
    if not Path(GIT_BASH).exists():
        pytest.skip("Windows clients need WSL and Git for Windows.")
    run = functools.partial(
        _run,
        [GIT_BASH, "-lc"],
        # Windows programs only get the variables that `WSLENV` lists.
        WSLENV="PGHOST:PGPORT:PGDATABASE:PGUSER:PGPASSWORD",
    )
    if run(f"ls -d {WINDOWS_FOLDER} || true"):
        pytest.skip("The Windows user has a certificate, which the test would replace.")
    yield run
    run(f"rm -r {WINDOWS_FOLDER}")


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("system", ["linux", "windows"])
def test_clients_shall_find_the_certificate_that_the_readme_creates(
    pod, user, passwords, request, system, client
):
    run = request.getfixturevalue(system)
    section = (ROOT / "README.md").read_text().split("### Create Client Certificate")[1]
    linux_command, windows_command = re.findall(r"```sh\n(.+?)```", section, re.DOTALL)
    command = linux_command if system == "linux" else windows_command
    certificate = run(command.replace("john_doe", user) + "cat postgresql.crt")
    result = pod.exec("pgmesh-add-certificate", user, stdin=certificate)
    assert result.returncode == 0, result.stderr

    packages, program = CLIENTS[client]
    role = run(
        f"uv run --no-project --python 3.12 {packages} python -",
        stdin=program,
        PGHOST="localhost",
        PGPORT=str(PG_PORT),
        PGDATABASE=PG_DATABASE,
        PGUSER=user,
        PGPASSWORD=passwords[user],
    )
    assert role.strip() == user


def test_no_role_shall_need_a_certificate_by_default(pod):
    result = pod.psql(
        "SELECT count(*) FROM pg_auth_members"
        " WHERE roleid = 'requires_certificate'::regrole"
    )
    assert result.stdout.strip() == "0"


def test_shall_accept_a_registered_certificate_with_the_password(
    connect, user, client_certificate
):
    connect(user, **client_certificate).execute("SELECT 1")


def test_shall_refuse_a_login_without_a_certificate(connect, user, client_certificate):
    with pytest.raises(psycopg.OperationalError, match="valid client certificate"):
        connect(user)


def test_shall_refuse_a_registered_certificate_with_a_wrong_password(
    connect, user, client_certificate
):
    with pytest.raises(psycopg.OperationalError, match="authentication failed"):
        connect(user, password="wrong", **client_certificate)


def test_shall_refuse_an_unregistered_certificate(
    connect, user, client_certificate, tmp_path
):
    with pytest.raises(psycopg.OperationalError, match="unknown ca"):
        connect(user, **_create(tmp_path / "unregistered", user))


def test_readme_shall_remove_a_developer_with_schema_and_certificate(
    pod, connect, user, client_certificate, passwords
):
    connection = connect(user, **client_certificate)
    connection.execute("SET ROLE NONE")
    connection.execute("CREATE SCHEMA own_schema")
    section = (ROOT / "README.md").read_text().split("### Remove Developer")[1]
    commands = re.search(r"```sh\n(.+?)systemctl", section, re.DOTALL)[1]
    _run(["bash", "-ec"], commands.replace("john_doe", user))
    pod.stop()
    pod.start()
    _create_member(pod, passwords, user, "developer")
    pod.psql(f"GRANT requires_certificate TO {user}")
    # No certificate is left, unless a test registered one for another role.
    with pytest.raises(psycopg.OperationalError, match="root certificate|unknown ca"):
        connect(user, **client_certificate)


def test_shall_refuse_the_certificate_of_another_role(
    pod, connect, user, client_certificate, tmp_path
):
    other_certificate = _create(tmp_path / "other", OTHER_USER)
    assert _register(pod, OTHER_USER, other_certificate).returncode == 0
    with pytest.raises(psycopg.OperationalError, match="authentication failed"):
        connect(user, **other_certificate)


def test_shall_refuse_a_certificate_that_another_role_signed(
    pod, connect, user, client_certificate, tmp_path
):
    other_certificate = _create(tmp_path / "other", OTHER_USER)
    assert _register(pod, OTHER_USER, other_certificate).returncode == 0
    forged = dict(sslcert=str(tmp_path / "crt"), sslkey=str(tmp_path / "key"))
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc"]
        + ["-subj", f"/CN={user}", "-addext", NO_CA]
        + ["-CA", other_certificate["sslcert"], "-CAkey", other_certificate["sslkey"]]
        + ["-out", forged["sslcert"], "-keyout", forged["sslkey"]],
        check=True,
        capture_output=True,
    )
    with pytest.raises(psycopg.OperationalError, match="unknown ca|invalid CA"):
        connect(user, **forged)


def test_new_certificate_shall_replace_the_previous_one(
    pod, connect, user, client_certificate, tmp_path
):
    new_certificate = _create(tmp_path / "new", user)
    assert _register(pod, user, new_certificate).returncode == 0
    connect(user, **new_certificate)
    with pytest.raises(psycopg.OperationalError, match="unknown ca"):
        connect(user, **client_certificate)


@pytest.mark.parametrize(
    ("role", "extension"),
    [(USER, "basicConstraints=CA:TRUE"), (OTHER_USER, NO_CA)],
    ids=["CA certificate", "certificate of another role"],
)
def test_shall_not_register_an_unsuitable_certificate(
    pod, connect, user, client_certificate, tmp_path, role, extension
):
    result = _register(pod, user, _create(tmp_path / "unsuitable", role, extension))
    assert result.returncode != 0
    assert f"must have the subject CN={user}" in result.stderr
    connect(user, **client_certificate)


def test_roles_outside_the_group_shall_log_in_without_a_certificate(
    connect, client_certificate, developer, viewer
):
    for role in (developer, viewer):
        connect(role).execute("SELECT 1")


def test_shall_require_a_certificate_from_members_of_a_member(
    pod, connect, user, client_certificate, viewer
):
    pod.psql(f"REVOKE requires_certificate FROM {user}")
    connect(user)
    pod.psql("GRANT requires_certificate TO developer")
    try:
        with pytest.raises(psycopg.OperationalError, match="valid client certificate"):
            connect(user)
        connect(user, **client_certificate)
        connect(viewer)
    finally:
        pod.psql("REVOKE requires_certificate FROM developer")


def test_developer_shall_not_remove_the_requirement(connect, user, client_certificate):
    connection = connect(user, **client_certificate)
    for role in ("sqlmesh", "NONE"):
        connection.execute(f"SET ROLE {role}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(f"REVOKE requires_certificate FROM {user}")


def test_shall_keep_registered_certificates_after_a_restart(
    pod, connect, user, client_certificate
):
    pod.stop()
    pod.start()
    connect(user, **client_certificate)
