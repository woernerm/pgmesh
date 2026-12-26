"""Tests of client authentication and of the server certificate."""

import subprocess

import psycopg
import pytest

from tests.system.conftest import PG_DATABASE, PG_PORT
from tests.system.pod import CONTAINER, DATA_DIR

CERTIFICATE_COPY = "/run/pgmesh/server.crt"


def test_shall_publish_postgresql_on_pg_port_only(pod):
    ports = subprocess.run(
        ["podman", "port", CONTAINER], capture_output=True, text=True, check=True
    )
    assert ports.stdout.splitlines() == [f"5432/tcp -> 0.0.0.0:{PG_PORT}"]


def test_shall_refuse_tcp_connections_without_tls(connect):
    with pytest.raises(psycopg.OperationalError, match="no encryption"):
        connect("sqlmesh", sslmode="disable")


def test_shall_refuse_tls_1_2(connect, developer):
    with pytest.raises(psycopg.OperationalError, match="protocol version"):
        connect(developer, ssl_max_protocol_version="TLSv1.2")


def test_shall_refuse_postgres_over_tcp(connect):
    with pytest.raises(psycopg.OperationalError, match='rejects .* user "postgres"'):
        connect("postgres")


def test_shall_let_postgres_log_in_over_the_unix_socket(pod):
    result = pod.psql("SELECT current_user, current_database()")
    assert result.stdout.strip() == f"postgres|{PG_DATABASE}"


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_shall_require_a_password_from_loopback_addresses(pod, host):
    result = pod.exec(
        "psql", f"--host={host}", "--username=sqlmesh", "--command=SELECT"
    )
    assert "no password supplied" in result.stderr


def test_shall_refuse_a_wrong_password(connect, developer):
    with pytest.raises(
        psycopg.OperationalError, match="password authentication failed"
    ):
        connect(developer, password="wrong")


def test_shall_log_in_sqlmesh_with_the_password_of_its_secret(pod, passwords):
    assert pod.engine_can_log_in(passwords["sqlmesh"])


def test_psql_password_command_shall_not_change_the_password_of_sqlmesh(
    pod, developer, passwords
):
    login = ("env", f"PGPASSWORD={passwords[developer]}", "psql", "--host=localhost")
    try:
        result = pod.exec(
            *login, f"--username={developer}", r"--command=\password", stdin="new\n" * 2
        )
        # The question for the password proves that the developer was logged in.
        assert 'Enter new password for user "sqlmesh"' in result.stderr
        assert pod.engine_can_log_in(passwords["sqlmesh"])
    finally:
        pod.psql(f"ALTER ROLE sqlmesh PASSWORD '{passwords['sqlmesh']}'")


def test_removed_developer_shall_not_log_in_as_sqlmesh(pod, connect, passwords):
    pod.psql("CREATE ROLE jean_dupont LOGIN IN ROLE developer PASSWORD 'initial-password'")
    try:
        connect("jean_dupont", password="initial-password").execute(
            "ALTER ROLE sqlmesh PASSWORD 'stolen-password'"
        )
        assert pod.psql("DROP ROLE jean_dupont").returncode == 0
        # The login of the engine proves that `sqlmesh` has the stolen password.
        assert pod.engine_can_log_in("stolen-password")
        with pytest.raises(psycopg.OperationalError, match='rejects .* user "sqlmesh"'):
            connect("sqlmesh", password="stolen-password")
    finally:
        pod.psql(f"ALTER ROLE sqlmesh PASSWORD '{passwords['sqlmesh']}'")


def test_shall_identify_with_the_domain_certificate_given_after_its_key(
    connect, developer
):
    # `verify-ca` fails unless the server presents the certificate in `sslrootcert`.
    connect(developer, sslmode="verify-ca")


def test_shall_support_channel_binding(connect, developer):
    connect(developer, sslmode="require", channel_binding="require")


def test_certificate_copy_for_clients_shall_hold_the_certificate_only(pod, certificate):
    certificate_file, _ = certificate
    assert pod.exec("cat", CERTIFICATE_COPY).stdout == certificate_file.read_text()


def test_shall_keep_the_key_off_the_data_volume(pod):
    result = pod.exec(
        "grep", "--recursive", "--files-with-matches", "PRIVATE KEY", DATA_DIR
    )
    # grep exits with 1 if it finds nothing, and with 2 on an error.
    assert result.returncode == 1, result.stdout + result.stderr
