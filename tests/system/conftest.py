"""Fixtures that run pgmesh in a throwaway pod and connect to its PostgreSQL.

All tests share one pod, built from the Containerfile and quadlets of the working tree.
"""

import secrets
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest

from tests.system.pod import CONTAINER, DROP_INS_DIR, ENGINE, Pod, existing_object

ROOT = Path(__file__).parents[2]
IMAGE = "localhost/pgmesh:test"
# These differ from `defaults.env`, so the tests check that `custom.env` overrides it.
PG_PORT = 55432
PG_DATABASE = "analytics"
# Short, so that the tests of the engine see several runs. A run of the test project
# takes about 1.5 s, and the tests of the engine require runs of at most a third of
# the run interval.
RUN_INTERVAL_S = 10
# The engine downloads through mitmproxy, which intercepts TLS like Zscaler. It runs in
# the pod, as the pod cannot reach a port on the host's loopback address.
PROXY = "pgmesh-test-proxy"
PROXY_PORT = 8080
PROXY_QUADLET = """[Container]
ContainerName={name}
Image=docker.io/mitmproxy/mitmproxy:12.3.1
Pod=pgmesh.pod
# Level 2 logs complete URLs, so the tests can check which downloads passed the proxy.
Exec=mitmdump --listen-host 127.0.0.1 --listen-port {port} --set flow_detail=2
Volume={config_dir}:/home/mitmproxy/.mitmproxy:Z
"""
# Changes a setting that pgmesh leaves at its default, so a test can check that
# `custom.sql` ran.
CUSTOM_SQL = "ALTER SYSTEM SET pg_stat_statements.max = 1000;\n"
BUILD_TIMEOUT_S = 1800


@pytest.fixture(scope="session")
def passwords() -> dict[str, str]:
    """Return the current password of each role.

    Tests that change a password update this dictionary.
    """
    return dict(sqlmesh=secrets.token_hex(16))


@pytest.fixture(scope="session")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Create a self-signed domain certificate. Return the certificate and key files."""
    return _create_certificate(tmp_path_factory.mktemp("certificate"), "localhost")


@pytest.fixture(scope="session")
def proxy_certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create the CA with which the proxy intercepts TLS. Return its certificate file.

    mitmproxy reads the CA from the file `mitmproxy-ca.pem` in the same folder.
    """
    certificate, key = _create_certificate(
        tmp_path_factory.mktemp("proxy"),
        "pgmesh test proxy",
        # Python refuses a CA without this extension.
        "keyUsage=critical,keyCertSign",
    )
    (certificate.parent / "mitmproxy-ca.pem").write_text(
        key.read_text() + certificate.read_text()
    )
    return certificate


@pytest.fixture(scope="session")
def home(tmp_path_factory: pytest.TempPathFactory, proxy_certificate: Path) -> Path:
    """Create the home folder of the user who runs pgmesh, with its settings."""
    home = tmp_path_factory.mktemp("home")
    config_dir = home / ".config/pgmesh"
    config_dir.mkdir(parents=True)
    shutil.copy(ROOT / "defaults.env", config_dir)
    (config_dir / "custom.env").write_text(
        f"PG_PORT={PG_PORT}\nPG_DATABASE={PG_DATABASE}\n"
        f"RUN_INTERVAL_S={RUN_INTERVAL_S}\n"
        f"HTTP_PROXY=http://127.0.0.1:{PROXY_PORT}\n"
        f"HTTPS_PROXY=http://127.0.0.1:{PROXY_PORT}\n"
    )
    (config_dir / "custom.sql").write_text(CUSTOM_SQL)
    # The engine trusts the proxy's CA only, so a download past the proxy fails.
    (config_dir / "trusted_certs.pem").symlink_to(proxy_certificate)
    (home / DROP_INS_DIR).mkdir(parents=True)
    (home / DROP_INS_DIR / f"{PROXY}.container").write_text(
        PROXY_QUADLET.format(
            name=PROXY, port=PROXY_PORT, config_dir=proxy_certificate.parent
        )
    )
    # Drop-ins replace the released image with the image built for the tests.
    for container in (CONTAINER, ENGINE):
        drop_in = home / DROP_INS_DIR / f"{container}.container.d/image.conf"
        drop_in.parent.mkdir(parents=True)
        drop_in.write_text(f"[Container]\nImage={IMAGE}\n")
    return home


@pytest.fixture(scope="session")
def pod(
    home: Path, certificate: tuple[Path, Path], passwords: dict[str, str]
) -> Iterator[Pod]:
    """Start a pod, and remove it with its volume and secrets after the tests."""
    if existing := existing_object():
        pytest.exit(f"The {existing} exists. The tests would replace it.")
    # Without a value, podman takes the build argument from the environment, if set.
    subprocess.run(
        ["podman", "build", "--build-arg=POSTGRES_VERSION", "--tag", IMAGE, ROOT],
        check=True,
        timeout=BUILD_TIMEOUT_S,
    )
    pod = Pod(home)
    certificate_file, key_file = certificate
    # Put the key first, so a test checks that the order in the secret does not matter.
    pod.set_secret("domain_cert", key_file.read_text() + certificate_file.read_text())
    for role, password in passwords.items():
        pod.set_secret(f"{role}_password", password)
    try:
        pod.start()
        yield pod
    finally:
        pod.remove()


@pytest.fixture(scope="session")
def developer(pod: Pod, passwords: dict[str, str]) -> str:
    """Create a member of `developer` with a password."""
    return _create_member(pod, passwords, "john_doe", "developer")


@pytest.fixture(scope="session")
def viewer(pod: Pod, passwords: dict[str, str]) -> str:
    """Create a member of `viewer` with a password."""
    return _create_member(pod, passwords, "max_mustermann", "viewer")


@pytest.fixture
def connect(
    pod: Pod, certificate: tuple[Path, Path], passwords: dict[str, str]
) -> Iterator[Callable[..., psycopg.Connection]]:
    """Yield a function that connects over TCP like a client with the certificate.

    Keyword arguments override the default connection options, e.g. `password`. All
    connections close after the test.
    """
    connections = []

    def connect(role: str, **options: str) -> psycopg.Connection:
        defaults = dict(
            host="127.0.0.1",
            port=PG_PORT,
            dbname=PG_DATABASE,
            user=role,
            password=passwords.get(role, ""),
            sslmode="verify-ca",
            sslrootcert=certificate[0],
            connect_timeout=10,
        )
        connection = psycopg.connect(autocommit=True, **(defaults | options))
        connections.append(connection)
        return connection

    yield connect
    for connection in connections:
        connection.close()


def _create_certificate(folder: Path, name: str, *extensions: str) -> tuple[Path, Path]:
    """Create a self-signed certificate for `name` in `folder`.

    Return the certificate and key files.
    """
    certificate, key = folder / "server.crt", folder / "server.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-noenc", "-days", "1"]
        + ["-pkeyopt", "ec_paramgen_curve:P-256", "-subj", f"/CN={name}"]
        + [f"-addext={extension}" for extension in extensions]
        + ["-out", certificate, "-keyout", key],
        check=True,
        capture_output=True,
    )
    return certificate, key


def _create_member(pod: Pod, passwords: dict[str, str], role: str, group: str) -> str:
    """Create `role` in `group` and replace its initial password. Return the role."""
    initial_password, passwords[role] = secrets.token_hex(16), secrets.token_hex(16)
    login = ("env", f"PGPASSWORD={initial_password}", "psql", "--host=localhost")
    for result in (
        pod.psql(
            f"CREATE ROLE {role} LOGIN IN ROLE {group} PASSWORD '{initial_password}'"
        ),
        pod.exec(
            *login,
            f"--username={role}",
            "--command=SET ROLE NONE",
            f"--command=ALTER ROLE {role} PASSWORD '{passwords[role]}'",
        ),
    ):
        assert result.returncode == 0, result.stderr
    return role
