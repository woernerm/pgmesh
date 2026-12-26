"""Tests of the upgrade to the next major version of PostgreSQL with `install.sh`.

The tests install pgmesh with `install.sh` into the home folder of the pod. They come
last, as they replace the pod's data and image.
"""

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest

from tests.system.conftest import (
    BUILD_TIMEOUT_S,
    IMAGE,
    ROOT,
    _create_certificate,
    _create_member,
)
from tests.system.pod import CONTAINER, DATA_DIR, DROP_INS_DIR, ENGINE, VOLUMES, Pod

# A repository of their own keeps the tests from removing other images of pgmesh.
PREVIOUS_IMAGE = "localhost/pgmesh-upgrade-test:previous"
CURRENT_IMAGE = "localhost/pgmesh-upgrade-test:current"
# Runs the pod as systemd would, so that `install.sh` needs no user-systemd.
FAKE_SYSTEMCTL = """#!{python}
import sys
from pathlib import Path

sys.path.insert(0, {root!r})
from tests.system.pod import Pod

pod = Pod(Path.home())
if sys.argv[2] in ("stop", "restart"):
    pod.stop()
if sys.argv[2] in ("start", "restart"):
    pod.start()
"""
# Includes the downloads of the images and an upgrade.
INSTALL_TIMEOUT_S = 900
# Podman finds its storage through `HOME` unless these variables are set.
REAL_PODMAN_DIRS = dict(
    XDG_DATA_HOME=os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")),
    XDG_CONFIG_HOME=os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")),
)


def _postgres_major(image: str) -> int:
    """Return the major version of PostgreSQL in `image`."""
    result = subprocess.run(
        ["podman", "run", "--rm", image, "printenv", "PG_MAJOR"],
        check=True,
        capture_output=True,
        text=True,
    )
    return int(result.stdout)


def _server_major(pod: Pod) -> int:
    """Return the major version of the running PostgreSQL server."""
    return int(pod.psql("SHOW server_version_num").stdout) // 10000


def _named(kind: str) -> set[str]:
    """Return the names of the podman objects of `kind`, e.g. `volume`.

    Anonymous volumes are left out, as each start of an image with a `VOLUME` creates
    one with a new name.
    """
    result = subprocess.run(
        ["podman", kind, "ls", "--format", "{{.Name}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return {
        name for name in result.stdout.split() if not re.fullmatch("[0-9a-f]{64}", name)
    }


@pytest.fixture(scope="module")
def previous_image(pod: Pod) -> Iterator[str]:
    """Build the image of pgmesh with the previous major version of PostgreSQL."""
    previous_major = _postgres_major(IMAGE) - 1
    # The workflow sets the oldest major version that pgmesh supports.
    if previous_major < int(os.environ.get("OLDEST_POSTGRES_MAJOR", 0)):
        pytest.skip(f"pgmesh does not support PostgreSQL {previous_major}.")
    subprocess.run(
        ["podman", "build", f"--build-arg=POSTGRES_VERSION={previous_major}"]
        + ["--tag", PREVIOUS_IMAGE, ROOT],
        check=True,
        timeout=BUILD_TIMEOUT_S,
    )
    yield PREVIOUS_IMAGE
    pod.stop()
    subprocess.run(["podman", "rmi", "--ignore", PREVIOUS_IMAGE, CURRENT_IMAGE])


@pytest.fixture
def install(
    home: Path, tmp_path: Path
) -> Callable[[str], subprocess.CompletedProcess[str]]:
    """Return a function that runs `install.sh` with an image, as a user would."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    systemctl = FAKE_SYSTEMCTL.format(python=sys.executable, root=str(ROOT))
    (bin_dir / "systemctl").write_text(systemctl)
    (bin_dir / "loginctl").write_text("#!/bin/sh\n")
    for script in bin_dir.iterdir():
        script.chmod(0o755)
    env = os.environ | REAL_PODMAN_DIRS | dict(HOME=str(home))
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    def install(image: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", ROOT / "install.sh"],
            env=env | dict(PGMESH_IMAGE=image),
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            # Without a controlling terminal, `install.sh` cannot open `/dev/tty` and
            # skips the question for a developer instead of waiting for an answer.
            start_new_session=True,
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT_S,
        )

    return install


@pytest.fixture
def previous_installation(
    pod: Pod,
    home: Path,
    previous_image: str,
    install: Callable[[str], subprocess.CompletedProcess[str]],
) -> None:
    """Install pgmesh with the previous major version of PostgreSQL on empty volumes."""
    pod.stop()
    subprocess.run(["podman", "volume", "rm", "--force", *VOLUMES], check=True)
    subprocess.run(["podman", "rmi", "--ignore", CURRENT_IMAGE], check=True)
    # Without the drop-ins of the other tests, the quadlets of `install.sh` name the
    # image.
    for name in ("pgmesh", f"{CONTAINER}.container.d", f"{ENGINE}.container.d"):
        shutil.rmtree(home / DROP_INS_DIR / name, ignore_errors=True)
    result = install(previous_image)
    assert result.returncode == 0, result.stdout + result.stderr
    # A failed upgrade removes the image, so each test tags it again. `install.sh`
    # removes older images of the same repository, so the tag comes after it.
    subprocess.run(["podman", "tag", IMAGE, CURRENT_IMAGE], check=True)


def test_shall_keep_the_data_of_the_previous_major_version(
    pod, previous_installation, install
):
    pod.psql("CREATE TABLE upgrade_check AS SELECT 'kept' AS state")
    result = install(CURRENT_IMAGE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _server_major(pod) == _postgres_major(IMAGE)
    assert pod.psql("SELECT state FROM upgrade_check").stdout.strip() == "kept"


def test_users_shall_keep_their_passwords_after_the_upgrade(
    pod, previous_installation, install, connect
):
    passwords = {}
    user = _create_member(pod, passwords, "jos_bleau", "viewer")
    result = install(CURRENT_IMAGE)
    assert result.returncode == 0, result.stdout + result.stderr
    # The query would fail if the user had to change the password.
    connect(user, password=passwords[user]).execute("SELECT 1")


def test_users_shall_keep_their_certificates_after_the_upgrade(
    pod, previous_installation, install, connect, tmp_path
):
    passwords = {}
    user = _create_member(pod, passwords, "jos_bleau", "viewer")
    certificate, key = _create_certificate(tmp_path, user, "basicConstraints=CA:FALSE")
    pod.exec("pgmesh-add-certificate", user, stdin=certificate.read_text())
    pod.psql(f"GRANT requires_certificate TO {user}")
    result = install(CURRENT_IMAGE)
    assert result.returncode == 0, result.stdout + result.stderr
    with pytest.raises(psycopg.OperationalError, match="valid client certificate"):
        connect(user, password=passwords[user])
    connect(user, password=passwords[user], sslcert=certificate, sslkey=key)


def test_shall_delete_the_data_of_the_previous_major_version_after_the_start(
    pod, previous_installation, install
):
    result = install(CURRENT_IMAGE)
    assert result.returncode == 0, result.stdout + result.stderr
    previous_major = str(_postgres_major(IMAGE) - 1)
    assert previous_major not in pod.exec("ls", DATA_DIR).stdout.split()


def test_shall_upgrade_an_installation_that_never_started(
    pod, previous_installation, install
):
    pod.stop()
    subprocess.run(["podman", "volume", "rm", "--force", *VOLUMES], check=True)
    result = install(CURRENT_IMAGE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _server_major(pod) == _postgres_major(IMAGE)


def test_shall_restore_the_previous_installation_if_the_upgrade_fails(
    pod, previous_installation, install
):
    # pg_upgrade refuses data types that refer to system objects by their OID.
    pod.psql("CREATE TABLE upgrade_blocker AS SELECT 'now'::regproc AS function")
    volumes, secrets = _named("volume"), _named("secret")
    result = install(CURRENT_IMAGE)
    assert result.returncode != 0
    image = subprocess.run(
        ["podman", "inspect", "--format", "{{.ImageName}}", CONTAINER],
        check=True,
        capture_output=True,
        text=True,
    )
    assert image.stdout.strip() == PREVIOUS_IMAGE
    assert pod.psql("SELECT function FROM upgrade_blocker").stdout.strip() == "now"
    assert subprocess.run(["podman", "image", "exists", CURRENT_IMAGE]).returncode
    assert (_named("volume"), _named("secret")) == (volumes, secrets)
    current_major = str(_postgres_major(IMAGE))
    data_dirs = pod.exec("ls", DATA_DIR).stdout.split()
    assert not [name for name in data_dirs if name.startswith(current_major)]
