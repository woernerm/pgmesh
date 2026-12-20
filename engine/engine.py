#!/usr/bin/python3
"""Runs sqlmesh regularly.

The container `pgmesh-engine` runs this module. It runs SQLMesh every `RUN_INTERVAL_S`
seconds and on every `pgmesh_run` database notification. For this, it uses a copy of the
files found in the mounted volume.

Model changes are applied when the user creates a marker file `.reload` in the models
volume. As soon as the process starts, the marker file is deleted. The engine also
indicates its status by marker files: If model changes have been applied successfully,
the file `.deployed` is created. Otherwise the file `.failed` is created.
"""

import os
import signal
import subprocess
import sys
from signal import signal, SIGINT
from shutil import copytree, ignore_patterns, rmtree
from time import monotonic
from tempfile import TemporaryDirectory
from collections.abc import Callable
from pathlib import Path
from typing import Self

from psycopg import Connection, connect as db_connect

MODELS = Path("/models")
PASSWORD_FILE = Path("/run/secrets/sqlmesh_password")
RUN_CHANNEL = "pgmesh_run"
REFRESH = "pgmesh_refreshed"
POLL_INTERVAL_S = 1.0  # The longest time until the engine notices the file `.reload`.


class SQLMeshError(Exception):
    """Raised if sqlmesh exits with an error."""

    pass


class NoSQLMeshConfig(Exception):
    """Raised if there are no models to deploy."""

    pass

class NoLockFile(Exception):
    """ Raised if no supported lock file is present. """

    pass

class UVError(Exception):
    """ Raised for general uv-related errors. """

    pass


class Deployment:
    """Represents a temporary copy of an sqlmesh project.

    Entering the context copies the project and applies it to `prod`. A marker file is
    then written to the models volume to indicate success (file `.deployed`) or failure
    (file `.failed`).
    """

    DEPLOYED_FILE = Path(".deployed")
    """ Marker file indicating that sqlmesh did successfully apply model changes. """

    FAILED_FILE = Path(".failed")
    """ Marker file indicating sqlmesh failed to apply model changes. """

    RELOAD_FILE = Path(".reload")
    """ Marker file asking to apply model changes from the mounted volume. """

    CFG_FILE = tuple(
        Path(e) for e in 
        ("config.py", "config.yaml", "config.yml", "sqlmesh.yaml", "sqlmesh.yml")
    )
    """ The names an sqlmesh config file is allowed to have. """

    def _uv(self, *args: str) -> bool:
        """ Run uv with the given arguments. 
        
        Raises:
            UVError on error.
        """
        try:
            return subprocess.run(["uv", *args], cwd=self, check=True).returncode == 0
        except subprocess.CalledProcessError as e:
            raise UVError(str(e)) from e

    def _sqlmesh(self, *args: str) -> bool:
        """Run sqlmesh with the provided arguments.

        Output is written to stdout/stderr and ends up in the logs.
        """
        try:
            # By default, `uv run` installs the packages from `pyproject.toml`, which
            # may replace the pinned versions that `_create_venv` installed.
            return self._uv("run", "--no-sync", "--no-project", "sqlmesh", *args)
        except UVError as e:
            raise SQLMeshError(str(e)) from e

    def _create_venv(self):
        """ Creates a fresh virtual environment. """
        uvlock = Path("uv.lock")
        pylock = Path("pylock.toml")
        reqtxt = Path("requirements.txt")
        
        locks = (
            (uvlock, "sync", "--locked", "--exact", "--no-dev"),
            (pylock, "pip", "sync", "--strict", pylock),
            (reqtxt, "pip", "sync", "--strict", reqtxt) 
        )

        try:
            cmd = next(c for f, *c in locks if (self / f).exists())
            self._uv("venv", "--clear")
            self._uv(*cmd)    
        except StopIteration:
            supported = ", ".join(str(e) for e, *_ in locks)
            raise NoLockFile(f"You need a supported lockfile like {supported}.")

    def __init__(self, project: Path, on_refresh: Callable[[], None] | None = None):
        """Initialize the sqlmesh project.

        Args:
            on_refresh: Indicates that model data might have changed. Called after every
                successful `sqlmesh plan` and `sqlmesh run`.
        """
        self._directory = TemporaryDirectory()
        self._fct_refresh = on_refresh
        self._project = project
        self._success = False

    @property
    def project(self) -> Path:
        return Path(self._project)

    def _on_refresh(self):
        """Invoke the callback function."""
        if self._fct_refresh:
            self._fct_refresh()

    def run(self) -> bool:
        """Invoke `sqlmesh run`."""
        if not self:
            return False

        try:
            self._sqlmesh("run")
            self._on_refresh()
            return True
        except SQLMeshError as e:
            print(e, file=sys.stderr)
            return False

    def __enter__(self) -> Self:
        """Apply model changes to the database."""
        self._success = False  # Assume deployment fails. Then prove otherwise.

        # Remove marker files
        for f in (self.DEPLOYED_FILE, self.RELOAD_FILE, self.FAILED_FILE):
            (self._project / f).unlink(missing_ok=True)

        try:
            if not any((self._project / f).exists() for f in self.CFG_FILE):
                raise NoSQLMeshConfig("No sqlmesh project to deploy.")

            print("Deploying models...", flush=True)
            self._directory.__enter__()
            # The links in `.venv` point to the Python of the computer that the project 
            # was copied from. `copytree` fails if that Python does not exist here.
            copytree(
                self._project,
                self,
                ignore=ignore_patterns(".venv"),
                dirs_exist_ok=True,
            )
            self._create_venv()
            self._sqlmesh("migrate")
            self._sqlmesh("plan", "--auto-apply", "--no-prompts")
            self._on_refresh()
            (self._project / self.DEPLOYED_FILE).touch()
            self._success = True
            print("Models successfully deployed.", flush=True)
        except (SQLMeshError, NoSQLMeshConfig, UVError, NoLockFile) as e:
            print(e, file=sys.stderr)
        finally:
            if not self._success:
                (self._project / self.FAILED_FILE).touch()
                self._directory.cleanup()

        return self

    def __exit__(self, *exception: object) -> None:
        self._directory.__exit__(*exception)

    def __fspath__(self) -> str:
        return self._directory.name

    def __bool__(self) -> bool:
        """Return whether sqlmesh successfully applied all model changes."""
        return bool(self._success)


def loop(conn: Connection, run_interval_s: float, deployment: Deployment) -> None:
    """Refresh model data repeatedly until the `.reload` file is detected."""
    reload_file = deployment.project / Deployment.RELOAD_FILE
    if not deployment:
        print(f'Waiting for reload file "{reload_file}" to appear.', flush=True)

    def discard_requests():
        for _ in conn.notifies(timeout=0):
            pass

    discard_requests()  # Discard all previous run requests.
    deadline_s = monotonic() + run_interval_s
    while not reload_file.exists():
        timeout_s = min(POLL_INTERVAL_S, deadline_s - monotonic())
        notifications = list(conn.notifies(timeout=timeout_s, stop_after=1))
        if timeout_s <= 0 or notifications:
            deployment.run()
            discard_requests()  # Discard all intermediate run requests.
            deadline_s = monotonic() + run_interval_s


def main() -> None:
    """Run model and project data updates forever until an error occurs.

    After an error, e.g. a lost database connection, systemd starts the engine again.
    """
    os.environ["PGPASSWORD"] = PASSWORD_FILE.read_text().strip()
    run_interval_s = float(os.environ["RUN_INTERVAL_S"])

    with db_connect(autocommit=True) as conn:
        conn.execute(f"LISTEN {RUN_CHANNEL}")
        while True:
            with Deployment(MODELS, lambda: conn.execute(f"NOTIFY {REFRESH}")) as dep:
                loop(conn, run_interval_s, dep)


if __name__ == "__main__":
    # The image's stop signal is SIGINT, set by the PostgreSQL base image. Python would
    # raise `KeyboardInterrupt`, and so log a traceback and fail on every stop.
    signal(SIGINT, lambda *_: sys.exit())
    main()
