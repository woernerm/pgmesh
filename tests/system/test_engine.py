"""Tests of the engine, which runs the SQLMesh project of the models volume."""

import functools
import os
import re
import shutil
import subprocess
import time
import tomllib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

import psycopg
import pytest

from tests.system.conftest import (
    PG_DATABASE,
    PG_PORT,
    PROXY,
    PROXY_PORT,
    RUN_INTERVAL_S,
)
from tests.system.pod import CONTAINER, ENGINE, Pod

PROJECT_DIR = Path(__file__).parent / "project"
RELOAD_FILE = "/models/.reload"
DEPLOYED_FILE = "/models/.deployed"
FAILED_FILE = "/models/.failed"
BROKEN_MODEL_FILE = "/models/models/broken.sql"
# SQLMesh cannot parse the query, so `sqlmesh plan` fails before it changes `prod`.
BROKEN_MODEL = "MODEL (name pgmesh_test.broken, kind FULL);\n\nSELECT FROM ("
GREETING = "hello"
SELECT_GREETING = "SELECT greeting FROM pgmesh_test.greeting"
# Only the developer's copy of the project contains this model, the models volume not.
DIRECT_MODEL_FILE = "models/deployed_directly.sql"
DIRECT_MODEL = (
    "MODEL (name pgmesh_test.deployed_directly, kind FULL);\n\n"
    "SELECT 'laptop' AS deployed_from"
)
SELECT_DEPLOYED_FROM = "SELECT deployed_from FROM pgmesh_test.deployed_directly"
# A restart discards uv's cache, so uv downloads Python and the packages again.
DOWNLOAD_TIMEOUT_S = 600
# A run takes a few seconds on top of the run interval.
RUN_TIMEOUT_S = RUN_INTERVAL_S + 30
# Shorter than the run interval, but longer than a run.
REQUESTED_RUN_TIMEOUT_S = RUN_INTERVAL_S * 2 / 3
# The tests need a run to end within `REQUESTED_RUN_TIMEOUT_S`. Half of it leaves a
# margin for slower runs.
MAX_RUN_DURATION_S = REQUESTED_RUN_TIMEOUT_S / 2
# `podman stop` kills a container that has not stopped after 10 seconds.
STOP_TIMEOUT_S = 5
# The model `updated_at` has the shortest interval of SQLMesh, 5 minutes.
UPDATE_TIMEOUT_S = 300 + RUN_TIMEOUT_S
UPDATED_AT_CRON = "*/5 * * * *"
# Longer than the engine takes to apply the project after its first copy.
UPDATE_LEAD_S = 60
# The servers of the downloads of uv and DuckDB.
DOWNLOAD_SERVERS = {
    "releases.astral.sh",
    "pypi.org",
    "files.pythonhosted.org",
    "extensions.duckdb.org",
}
# `environment_ttl` in the project's `config.py`.
ENVIRONMENT_TTL_S = 60
PROJECT_PYTHON = "3.12"
# The platform of the engine's container, for which the test of an isolated environment
# downloads the wheels.
ISOLATED_PLATFORM = "x86_64-manylinux_2_28"
ISOLATED_UV_SETTINGS = """
[tool.uv]
no-index = true
find-links = ["wheels"]
python-install-mirror = "file:///models/python"
"""
# A dependency of the test project on Windows only.
WINDOWS_PACKAGE = "colorama"
PYPROJECT_FILE = "pyproject.toml"
UV_LOCK_FILE = "uv.lock"
REQUIREMENTS_FILE = "requirements.txt"
# Selects the Python version for a project without a `pyproject.toml`.
PYTHON_VERSION_FILE = ".python-version"
# These models download from the internet when they run.
ONLINE_MODEL_FILES = ("models/duckdb_version.sql", "models/https_status.py")
# Succeeds only if the engine can download from the internet.
INTERNET_CHECK = (
    "python3",
    "-c",
    "import urllib.request; urllib.request.urlopen('https://pypi.org/simple/colorama/')",
)


@functools.cache
def _updated_at_cron() -> str:
    """Return a cron of 5 minutes whose next tick is `UPDATE_LEAD_S` or a minute later.

    With the cron of the model file, the test of the update would wait up to 5
    minutes. The cache keeps the cron the same for all copies of the project, as a
    changed cron would change the model.
    """
    next_tick = datetime.now(UTC) + timedelta(seconds=UPDATE_LEAD_S + 60)
    return f"{next_tick.minute % 5}-59/5 * * * *"


def _write_project(folder: Path, greeting: str) -> None:
    """Write the test project with `greeting` in its SQL model to `folder`."""
    shutil.copytree(PROJECT_DIR, folder, dirs_exist_ok=True)
    model = folder / "models/greeting.sql"
    model.write_text(model.read_text().replace(GREETING, greeting))
    model = folder / "models/updated_at.sql"
    model.write_text(model.read_text().replace(UPDATED_AT_CRON, _updated_at_cron()))


def _copy_project(folder: Path, greeting: str) -> None:
    """Copy the test project with `greeting` in its SQL model into the models volume."""
    _write_project(folder, greeting)
    subprocess.run(["podman", "cp", f"{folder}/.", f"{ENGINE}:/models"], check=True)


def _wait_for_result(pod: Pod, sql: str, result: str, timeout_s: float) -> None:
    """Wait until the query `sql` returns `result`."""
    deadline_s = time.monotonic() + timeout_s
    while pod.psql(sql).stdout.strip() != result:
        if time.monotonic() > deadline_s:
            raise TimeoutError(f"{sql!r} does not return {result!r}.")
        time.sleep(1)


def _reload(pod: Pod) -> list[str]:
    """Request a reload, as a container that builds on pgmesh would, and wait for it.

    Return the marker files that exist after the reload. Deleting the markers first
    keeps the result of an earlier reload from being taken for the result of this one.
    """
    markers = (DEPLOYED_FILE, FAILED_FILE)
    command = f"rm -f {' '.join(markers)} && touch {RELOAD_FILE}"
    pod.exec("sh", "-c", command, container=ENGINE)
    deadline_s = time.monotonic() + RUN_TIMEOUT_S
    while time.monotonic() < deadline_s:
        existing = [
            marker
            for marker in markers
            if pod.exec("test", "-e", marker, container=ENGINE).returncode == 0
        ]
        if existing:
            return existing
        time.sleep(1)
    raise TimeoutError("The engine created no marker file.")


def _proxy_log() -> str:
    """Return the requests that passed the proxy."""
    logs = subprocess.run(
        ["podman", "logs", PROXY], check=True, capture_output=True, text=True
    )
    return logs.stdout + logs.stderr


def _download(folder: Path, *urls: str) -> None:
    """Download the files at `urls` into `folder`, under their decoded names."""
    folder.mkdir(parents=True, exist_ok=True)
    # `releases.astral.sh` refuses the user agent of `urllib`, but not that of curl.
    outputs = [["--output", unquote(url.rsplit("/", 1)[1]), url] for url in urls]
    subprocess.run(
        ["curl", "--fail", "--silent", "--show-error", "--location", "--parallel"]
        + [argument for output in outputs for argument in output],
        cwd=folder,
        check=True,
        timeout=DOWNLOAD_TIMEOUT_S,
    )


def _download_wheels(folder: Path, lock_file: Path) -> None:
    """Download the wheels of the test project for the engine's platform into `folder`.

    uv has no command to download wheels. Instead, `uv pip compile` writes a lock file
    that lists only the wheels for the given platform and Python version, with their
    URLs.
    """
    subprocess.run(
        ["uv", "pip", "compile", PROJECT_DIR / PYPROJECT_FILE, "--quiet"]
        + ["--python-version", PROJECT_PYTHON, "--python-platform", ISOLATED_PLATFORM]
        + ["--format", "pylock.toml", "--output-file", lock_file],
        check=True,
        timeout=DOWNLOAD_TIMEOUT_S,
    )
    packages = tomllib.loads(lock_file.read_text())["packages"]
    _download(folder, *[wheel["url"] for p in packages for wheel in p["wheels"]])


def _lock_local_wheels(folder: Path) -> None:
    """Replace the PyPI URLs in the lock file of the project with its local wheels.

    `uv lock` covers all platforms, so it needs the wheel of `WINDOWS_PACKAGE` as well.
    Installing the packages on Linux does not, so the project ships without this wheel.
    """
    packages = tomllib.loads((folder / UV_LOCK_FILE).read_text())["package"]
    package = next(p for p in packages if p["name"] == WINDOWS_PACKAGE)
    _download(folder / "wheels", package["wheels"][0]["url"])
    subprocess.run(["uv", "lock"], cwd=folder, check=True)
    for wheel in (folder / "wheels").glob(f"{WINDOWS_PACKAGE}-*.whl"):
        wheel.unlink()


def _download_python(pod: Pod, mirror: Path) -> None:
    """Download the Python of the test project into the folder `mirror`.

    uv in the engine's container names the archive that it would download. A mirror of
    uv replaces the part of the URL before the release, so the archive belongs in a
    subfolder named after the release.
    """
    downloads = pod.exec(
        "uv",
        "python",
        "list",
        PROJECT_PYTHON,
        "--only-downloads",
        "--show-urls",
        container=ENGINE,
    ).stdout
    url = re.search(r"^cpython-\S+\s+(\S+)$", downloads, flags=re.MULTILINE)[1]
    release = url.split("/")[-2]
    _download(mirror / release, url)


def _process_names(container: str) -> list[str]:
    """Return the names of the programs that currently run in `container`."""
    top = subprocess.run(
        ["podman", "top", container, "comm"], check=True, capture_output=True, text=True
    )
    return [line.strip() for line in top.stdout.splitlines()]


def _refreshed(connection: psycopg.Connection, timeout_s: float) -> bool:
    """Return whether `pgmesh_refreshed` arrives within `timeout_s`."""
    return bool(list(connection.notifies(timeout=timeout_s, stop_after=1)))


@pytest.fixture(scope="module")
def project(pod: Pod, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Copy the test project into the models volume, and wait until it is in `prod`."""
    _copy_project(tmp_path_factory.mktemp("project"), GREETING)
    pod.exec("touch", RELOAD_FILE, container=ENGINE)
    _wait_for_result(pod, SELECT_GREETING, GREETING, DOWNLOAD_TIMEOUT_S)


@pytest.fixture(scope="module")
def developer_sqlmesh(
    developer: str, passwords: dict[str, str], certificate: tuple[Path, Path]
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Return a function that runs sqlmesh on the host, as a developer would.

    The function takes the folder of the project and the arguments of sqlmesh, and
    returns the result of sqlmesh.
    """
    connection = dict(
        PGHOST="127.0.0.1",
        PGPORT=str(PG_PORT),
        PGDATABASE=PG_DATABASE,
        PGUSER=developer,
        PGPASSWORD=passwords[developer],
        PGSSLMODE="verify-ca",
        PGSSLROOTCERT=str(certificate[0]),
    )

    def sqlmesh(folder: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "run", "sqlmesh", *arguments],
            check=False,
            cwd=folder,
            env=os.environ | connection,
            capture_output=True,
            text=True,
            timeout=DOWNLOAD_TIMEOUT_S,
        )

    return sqlmesh


@pytest.fixture(scope="module")
def development_environment(
    project: None,
    developer_sqlmesh: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path_factory: pytest.TempPathFactory,
) -> subprocess.CompletedProcess[str]:
    """Plan the environment `dev` on the host, as a developer would.

    The SQL model differs from `prod`, so that SQLMesh creates its view in `dev`. Return
    the result of `sqlmesh plan`.
    """
    folder = tmp_path_factory.mktemp("development")
    _write_project(folder, "developed")
    return developer_sqlmesh(folder, "plan", "dev", "--auto-apply", "--no-prompts")


@pytest.fixture(scope="module")
def updated_at(pod: Pod, project: None) -> str:
    """Return the time of the last update of the model `updated_at`."""
    return pod.psql("SELECT updated_at FROM pgmesh_test.updated_at").stdout.strip()


@pytest.fixture(scope="module")
def restart(
    pod: Pod, project: None, tmp_path_factory: pytest.TempPathFactory
) -> tuple[float, str]:
    """Stop the engine with `podman stop`, and start it with a changed project.

    The tests of a restart share one restart, as the engine downloads Python and the
    packages again after each restart. Return the duration of the stop and the exit
    code of the engine.
    """
    _copy_project(tmp_path_factory.mktemp("restarted"), "restarted")
    started_s = time.monotonic()
    subprocess.run(["podman", "stop", ENGINE], check=True, capture_output=True)
    stop_duration_s = time.monotonic() - started_s
    state = subprocess.run(
        ["podman", "inspect", "--format={{.State.ExitCode}}", ENGINE],
        check=True,
        capture_output=True,
        text=True,
    )
    pod.restart(ENGINE)
    return stop_duration_s, state.stdout.strip()


@pytest.fixture
def refreshes(project: None, connect, developer: str) -> psycopg.Connection:
    """Return a connection that listens for `pgmesh_refreshed`, right after a run.

    The fixture requests a run and waits for it. A run starts a new run interval, so
    the next scheduled run starts only after `RUN_INTERVAL_S`. The tests rely on runs
    that take at most `MAX_RUN_DURATION_S`, so the fixture fails for a longer run.
    """
    connection = connect(developer)
    connection.execute("LISTEN pgmesh_refreshed")
    started_s = time.monotonic()
    connection.execute("NOTIFY pgmesh_run")
    assert _refreshed(connection, RUN_TIMEOUT_S)
    run_duration_s = time.monotonic() - started_s
    if run_duration_s > MAX_RUN_DURATION_S:
        pytest.fail(
            f"A run took {run_duration_s:.1f} s, longer than {MAX_RUN_DURATION_S:.1f} s."
            " Raise `RUN_INTERVAL_S` in `tests/system/conftest.py`."
        )
    return connection


@pytest.fixture
def broken_project(pod: Pod, project: None, tmp_path: Path) -> Iterator[None]:
    """Add a model that SQLMesh cannot parse to the models volume.

    After the test, the fixture applies the project without the model again, so that
    the next tests find a project that SQLMesh can apply.
    """
    model = tmp_path / "broken.sql"
    model.write_text(BROKEN_MODEL)
    subprocess.run(["podman", "cp", model, f"{ENGINE}:{BROKEN_MODEL_FILE}"], check=True)
    yield
    pod.exec("rm", BROKEN_MODEL_FILE, container=ENGINE)
    assert _reload(pod) == [DEPLOYED_FILE]


@pytest.fixture
def project_without_pyproject(
    pod: Pod, project: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Replace the `pyproject.toml` in the models volume with a `requirements.txt`.

    After the test, the fixture applies the original project again, so that the next
    tests find a project with a `pyproject.toml`.
    """
    folder = tmp_path_factory.mktemp("without_pyproject")
    _write_project(folder, "without pyproject")
    subprocess.run(
        ["uv", "export", "--quiet", "--locked", "--no-dev", "--no-emit-project"]
        + ["--output-file", REQUIREMENTS_FILE],
        cwd=folder,
        check=True,
    )
    (folder / PYTHON_VERSION_FILE).write_text(PROJECT_PYTHON)
    for file_name in (PYPROJECT_FILE, UV_LOCK_FILE):
        (folder / file_name).unlink()
        pod.exec("rm", f"/models/{file_name}", container=ENGINE)
    subprocess.run(["podman", "cp", f"{folder}/.", f"{ENGINE}:/models"], check=True)
    yield
    for file_name in (REQUIREMENTS_FILE, PYTHON_VERSION_FILE):
        pod.exec("rm", f"/models/{file_name}", container=ENGINE)
    _copy_project(tmp_path_factory.mktemp("with_pyproject"), GREETING)
    assert _reload(pod) == [DEPLOYED_FILE]


@pytest.fixture
def direct_deployment(
    pod: Pod,
    project: None,
    developer_sqlmesh: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> Iterator[subprocess.CompletedProcess[str]]:
    """Add a model to `prod` from the host, as a developer would, but not to the volume.

    So the engine's copy of the project is outdated. `--skip-backfill` leaves the table
    of the model empty, so that only a run of the engine fills it. Yield the result of
    `sqlmesh plan`. After the test, the fixture applies the project of the models volume
    again, so that the next tests find `prod` as the volume describes it.
    """
    subprocess.run(["podman", "cp", f"{ENGINE}:/models/.", tmp_path], check=True)
    (tmp_path / DIRECT_MODEL_FILE).write_text(DIRECT_MODEL)
    yield developer_sqlmesh(
        tmp_path, "plan", "--skip-backfill", "--auto-apply", "--no-prompts"
    )
    assert _reload(pod) == [DEPLOYED_FILE]


@pytest.fixture
def isolated_project(pod: Pod, project: None, tmp_path: Path) -> Iterator[None]:
    """Copy a project with its wheels and Python into the models volume, and stop the
    proxy.

    The engine trusts only the proxy's CA, so without the proxy it cannot download
    anything over HTTPS. The project leaves out the models that download when they run.
    After the test, the fixture starts the proxy again.
    """
    folder = tmp_path / "project"
    _write_project(folder, "isolated")
    for model_file in ONLINE_MODEL_FILES:
        (folder / model_file).unlink()
    with (folder / PYPROJECT_FILE).open("a") as pyproject:
        pyproject.write(ISOLATED_UV_SETTINGS)
    _download_wheels(folder / "wheels", tmp_path / "pylock.toml")
    _lock_local_wheels(folder)
    _download_python(pod, folder / "python")
    subprocess.run(["podman", "cp", f"{folder}/.", f"{ENGINE}:/models"], check=True)
    # Reaching the internet with the proxy proves that the test's check detects it.
    assert pod.exec(*INTERNET_CHECK, container=ENGINE).returncode == 0
    subprocess.run(["podman", "stop", PROXY], check=True, capture_output=True)
    yield
    pod.restart(PROXY)


@pytest.fixture(scope="module", autouse=True)
def long_waits(
    updated_at: str, development_environment: subprocess.CompletedProcess[str]
) -> None:
    """Plan `dev` and record the last update of `updated_at` before all other tests.

    The tests that wait for the expiry of `dev` and for the next update of `updated_at`
    come last in this module, so that their waits overlap with the other tests. The
    test of `dev` comes first, as `dev` expires after `ENVIRONMENT_TTL_S`.
    """


def test_developer_shall_plan_a_development_environment(pod, development_environment):
    assert development_environment.returncode == 0, development_environment.stderr
    result = pod.psql("SELECT greeting FROM pgmesh_test__dev.greeting")
    assert result.stdout.strip() == "developed"


def test_shall_apply_the_project_when_the_reload_file_appears(pod, project, tmp_path):
    _copy_project(tmp_path, "reloaded")
    pod.exec("touch", RELOAD_FILE, container=ENGINE)
    _wait_for_result(pod, SELECT_GREETING, "reloaded", RUN_TIMEOUT_S)
    assert pod.exec("test", "-e", RELOAD_FILE, container=ENGINE).returncode == 1


def test_shall_notify_clients_after_a_reload(pod, refreshes, tmp_path):
    _copy_project(tmp_path, "notified")
    pod.exec("touch", RELOAD_FILE, container=ENGINE)
    # The engine notices the reload file before the next scheduled run is due. So the
    # first notification after the run of `refreshes` comes from the reload.
    assert _refreshed(refreshes, RUN_TIMEOUT_S)
    assert pod.psql(SELECT_GREETING).stdout.strip() == "notified"


def test_shall_create_the_deployed_file_if_sqlmesh_applied_the_project(pod, project):
    assert _reload(pod) == [DEPLOYED_FILE]


def test_shall_apply_a_project_without_a_pyproject_toml(pod, project_without_pyproject):
    files = pod.exec("ls", "-A", "/models", container=ENGINE).stdout.split()
    assert REQUIREMENTS_FILE in files
    assert PYPROJECT_FILE not in files
    assert _reload(pod) == [DEPLOYED_FILE]
    assert pod.psql(SELECT_GREETING).stdout.strip() == "without pyproject"


def test_shall_create_the_failed_file_if_sqlmesh_failed(pod, broken_project):
    assert _reload(pod) == [FAILED_FILE]


def test_shall_not_run_the_project_after_a_failed_deployment(
    pod, broken_project, connect, developer
):
    assert _reload(pod) == [FAILED_FILE]
    refreshes = connect(developer)
    refreshes.execute("LISTEN pgmesh_refreshed")
    connect(developer).execute("NOTIFY pgmesh_run")
    # The wait covers the requested run and the next scheduled run.
    assert not _refreshed(refreshes, RUN_TIMEOUT_S)


def test_shall_run_models_that_a_developer_deployed_to_prod_directly(
    pod, direct_deployment, connect, developer
):
    assert direct_deployment.returncode == 0, direct_deployment.stderr
    # An empty table proves that the plan did not fill it, so that the engine must.
    assert pod.psql(SELECT_DEPLOYED_FROM).stdout.strip() == ""
    connect(developer).execute("NOTIFY pgmesh_run")
    _wait_for_result(pod, SELECT_DEPLOYED_FROM, "laptop", RUN_TIMEOUT_S)


def test_engine_shall_stop_at_once_and_without_error(restart):
    stop_duration_s, exit_code = restart
    assert stop_duration_s < STOP_TIMEOUT_S
    assert exit_code == "0"


# Comes after the test of the stop, so that the next tests start after the engine
# applied the project again.
@pytest.mark.timeout(DOWNLOAD_TIMEOUT_S + 60)
def test_shall_apply_the_project_after_a_restart(pod, restart):
    _wait_for_result(pod, SELECT_GREETING, "restarted", DOWNLOAD_TIMEOUT_S)


def test_shall_run_the_project_every_run_interval(refreshes):
    started_s = time.monotonic()
    assert _refreshed(refreshes, RUN_TIMEOUT_S)
    assert time.monotonic() - started_s >= RUN_INTERVAL_S


def test_shall_run_the_project_on_a_run_request(refreshes, connect, developer):
    connect(developer).execute("NOTIFY pgmesh_run")
    assert _refreshed(refreshes, REQUESTED_RUN_TIMEOUT_S)


def test_shall_start_a_new_run_interval_after_a_requested_run(
    refreshes, connect, developer
):
    time.sleep(RUN_INTERVAL_S / 2)
    connect(developer).execute("NOTIFY pgmesh_run")
    assert _refreshed(refreshes, REQUESTED_RUN_TIMEOUT_S)
    # Without a new run interval, the scheduled run would end within this wait.
    assert not _refreshed(refreshes, REQUESTED_RUN_TIMEOUT_S)


def test_shall_discard_run_requests_received_during_a_run(
    refreshes, connect, developer
):
    client = connect(developer)
    client.execute("NOTIFY pgmesh_run")
    # A run takes several seconds, so this request arrives during the run.
    time.sleep(0.5)
    client.execute("NOTIFY pgmesh_run")
    assert _refreshed(refreshes, REQUESTED_RUN_TIMEOUT_S)
    assert not _refreshed(refreshes, REQUESTED_RUN_TIMEOUT_S)


def test_shall_run_python_models_with_the_python_version_of_the_project(pod, project):
    result = pod.psql("SELECT python_version FROM pgmesh_test.python_version")
    assert result.stdout.strip() == "3.12"


def test_shall_run_models_with_the_duckdb_gateway(pod, project):
    result = pod.psql("SELECT duckdb_version FROM pgmesh_test.duckdb_version")
    assert result.stdout.startswith("v1.5.6")


@pytest.mark.parametrize(
    "download",
    [
        pytest.param("cpython-3.12", id="python"),
        pytest.param("files.pythonhosted.org/packages", id="packages"),
        pytest.param("extensions.duckdb.org", id="duckdb-extensions"),
    ],
)
def test_shall_download_through_the_proxy(project, download):
    assert download in _proxy_log()


def test_shall_connect_to_download_servers_only(project):
    servers = set(re.findall(r"server connect ([^:\s]+):", _proxy_log()))
    assert servers <= DOWNLOAD_SERVERS


def test_python_models_shall_check_https_servers_against_the_trusted_certs(
    pod, project
):
    result = pod.psql("SELECT status FROM pgmesh_test.https_status")
    assert result.stdout.strip() == "200"


def test_viewer_shall_read_the_models_of_the_prod_environment(project, connect, viewer):
    assert connect(viewer).execute(SELECT_GREETING).fetchone()


def test_shall_check_https_servers_against_the_read_only_trusted_certs(
    pod, proxy_certificate
):
    result = pod.exec("sh", "-c", 'cat "$SSL_CERT_FILE"', container=ENGINE)
    assert result.stdout == proxy_certificate.read_text()
    writable = pod.exec("sh", "-c", 'test -w "$SSL_CERT_FILE"', container=ENGINE)
    assert writable.returncode == 1


def test_shall_run_postgresql_in_its_own_container_only(pod):
    # Finding PostgreSQL in its own container proves that the search works.
    assert "postgres" in _process_names(CONTAINER)
    assert "postgres" not in _process_names(ENGINE)


def test_engine_shall_not_access_the_shared_memory_of_postgresql(pod):
    # Finding the files in PostgreSQL's own container proves that the search works.
    assert "PostgreSQL." in pod.exec("ls", "/dev/shm").stdout
    assert "PostgreSQL." not in pod.exec("ls", "/dev/shm", container=ENGINE).stdout


def test_pod_shall_listen_on_the_port_of_postgresql_only(pod, project):
    sockets = pod.exec("cat", "/proc/net/tcp", "/proc/net/tcp6", container=ENGINE)
    rows = [line.split() for line in sockets.stdout.splitlines()]
    # The state `0A` means `LISTEN`. The local address ends with the port in hex.
    ports = {int(row[1].split(":")[-1], 16) for row in rows if row[3] == "0A"}
    # Only the tests add the proxy to the pod.
    assert ports == {5432, PROXY_PORT}


@pytest.mark.timeout(UPDATE_TIMEOUT_S + 60)
def test_shall_update_the_model_data_on_schedule(pod, updated_at):
    later = f"SELECT updated_at > '{updated_at}' FROM pgmesh_test.updated_at"
    _wait_for_result(pod, later, "t", UPDATE_TIMEOUT_S)


@pytest.mark.timeout(ENVIRONMENT_TTL_S + RUN_TIMEOUT_S + 60)
def test_shall_drop_expired_environments(pod, development_environment):
    assert development_environment.returncode == 0, development_environment.stderr
    schemas = "SELECT count(*) FROM pg_namespace WHERE nspname = 'pgmesh_test__dev'"
    _wait_for_result(pod, schemas, "0", ENVIRONMENT_TTL_S + RUN_TIMEOUT_S)


# Comes last, as the engine downloads Python and the packages again after a restart.
def test_engine_shall_restart_after_it_lost_the_database_connection(pod, project):
    sessions = "FROM pg_stat_activity WHERE usename = 'sqlmesh'"
    terminated = pod.psql(f"SELECT bool_and(pg_terminate_backend(pid)) {sessions}")
    assert terminated.stdout.strip() == "t"
    pod.restart_after_failure(ENGINE)
    _wait_for_result(pod, f"SELECT count(*) > 0 {sessions}", "t", RUN_TIMEOUT_S)


# Comes after the last test, as it leaves a project without the models that download
# from the internet.
@pytest.mark.timeout(DOWNLOAD_TIMEOUT_S + 60)
def test_shall_apply_the_project_without_internet_access(pod, isolated_project):
    assert pod.exec(*INTERNET_CHECK, container=ENGINE).returncode != 0
    # A restart discards uv's cache and Python, so uv installs both from the volume.
    pod.restart(ENGINE)
    _wait_for_result(pod, SELECT_GREETING, "isolated", DOWNLOAD_TIMEOUT_S)
