"""Tests of the engine's functions, with a fake `uv` and a fake database connection."""

import os
import runpy
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from importlib.metadata import distributions
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import psycopg
import pytest

from engine import engine
from tests.engine.conftest import (
    CONFIG_FILE,
    LOCK_FILE,
    MODEL,
    MODEL_FILE,
    FakeConnection,
)

CREATE_VENV = "venv --clear"
INSTALL = f"pip sync --strict {LOCK_FILE}"
MIGRATE = "run --no-sync --no-project sqlmesh migrate"
PLAN = "run --no-sync --no-project sqlmesh plan --auto-apply --no-prompts"
RUN = "run --no-sync --no-project sqlmesh run"
DEPLOY = [CREATE_VENV, INSTALL, MIGRATE, PLAN]
PASSWORD = "0123456789abcdef"
# Long enough that no run is due during a test, unless the test shortens it.
RUN_INTERVAL_S = 3600
SUCCESS_FILE = engine.Deployment.DEPLOYED_FILE
FAILED_FILE = engine.Deployment.FAILED_FILE
RELOAD_FILE = engine.Deployment.RELOAD_FILE
# Replaces SQLMesh and records the prefix of the Python environment that `uv` runs it
# in. `uv run` puts the environment's `bin` folder first on `PATH`, so `env` finds the
# environment's interpreter.
FAKE_SQLMESH = """#!/usr/bin/env python3
import sys
from pathlib import Path

with open(Path(sys.argv[0]).with_suffix(".prefixes"), "a") as prefixes:
    print(sys.prefix, file=prefixes)
"""
LOCKED_PACKAGE = "locked"
DEV_PACKAGE = "unlocked"
# Allows every version of the locked package, so that only a lock file pins it.
PYPROJECT = f"""[project]
name = "john-doe-models"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["{LOCKED_PACKAGE}"]

[dependency-groups]
dev = ["{DEV_PACKAGE}"]
"""


@pytest.fixture
def run_main(
    models_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[FakeConnection], None]:
    """Return a function that runs `engine.main()` until the given connection fails."""
    password_file = tmp_path / "sqlmesh_password"
    password_file.write_text(f"{PASSWORD}\n")
    monkeypatch.setattr(engine, "PASSWORD_FILE", password_file)
    monkeypatch.setenv("RUN_INTERVAL_S", str(RUN_INTERVAL_S))
    # `main()` sets the variable, so `monkeypatch` restores it after the test.
    monkeypatch.setenv("PGPASSWORD", "")

    def run_main(connection: FakeConnection) -> None:
        monkeypatch.setattr(engine, "db_connect", lambda **_: connection)
        with pytest.raises(psycopg.OperationalError):
            engine.main()

    return run_main


@pytest.fixture
def locked_deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[engine.Deployment]:
    """Yield a deployment whose folder contains all supported lock files.

    Each lock file pins a different version of the same package, so that the installed
    version shows which lock file the engine used. The newest version is not pinned by
    any lock file. The real `uv` installs the packages from a local folder, so that the
    tests need no network.
    """
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for version in ("1.0", "2.0", "3.0", "4.0"):
        _write_wheel(wheels, LOCKED_PACKAGE, version)
    _write_wheel(wheels, DEV_PACKAGE, "1.0")
    monkeypatch.setenv("UV_NO_INDEX", "1")
    monkeypatch.setenv("UV_FIND_LINKS", str(wheels))

    deployment = engine.Deployment(tmp_path)
    project = Path(deployment)
    (project / "pyproject.toml").write_text(PYPROJECT)
    (project / "requirements.txt").write_text(f"{LOCKED_PACKAGE}==3.0\n")
    for command, requirement in (
        (["lock", "--upgrade-package", f"{LOCKED_PACKAGE}==1.0"], ""),
        (
            ["pip", "compile", "-", "--output-file", "pylock.toml"],
            f"{LOCKED_PACKAGE}==2.0",
        ),
    ):
        subprocess.run(
            ["uv", *command], cwd=project, input=requirement, text=True, check=True
        )
    with deployment._directory:
        yield deployment


def _write_wheel(folder: Path, name: str, version: str) -> None:
    """Write a wheel without any modules to `folder`."""
    metadata = f"{name}-{version}.dist-info"
    with ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as wheel:
        wheel.writestr(
            f"{metadata}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
        wheel.writestr(
            f"{metadata}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(f"{metadata}/RECORD", "")


def _installed_packages(project: Path) -> dict[str, str]:
    """Map the packages in the virtual environment of `project` to their versions."""
    site_packages = project.glob(".venv/lib/python*/site-packages")
    installed = distributions(path=[str(folder) for folder in site_packages])
    return {package.name: package.version for package in installed}


def test_deployment_shall_delete_the_reload_file(models_dir, uv):
    (models_dir / RELOAD_FILE).touch()
    with engine.Deployment(models_dir):
        assert not (models_dir / RELOAD_FILE).exists()


def test_deployment_shall_install_migrate_and_plan_a_copy_of_the_project(
    models_dir, uv
):
    with engine.Deployment(models_dir) as deployment:
        project = Path(deployment)
        assert project != models_dir
        assert (project / MODEL_FILE).read_text() == MODEL
        assert list(uv) == [(project, arguments) for arguments in DEPLOY]


def test_deployment_shall_not_copy_the_virtual_environment(models_dir, uv):
    python = models_dir / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to("/missing/python")
    with engine.Deployment(models_dir) as deployment:
        assert deployment
        assert not (Path(deployment) / ".venv").exists()


def test_deployment_shall_tell_whether_sqlmesh_applied_the_project(models_dir, uv):
    with engine.Deployment(models_dir) as deployment:
        assert deployment


@pytest.mark.parametrize("command", ["migrate", "plan"])
def test_deployment_shall_tell_whether_sqlmesh_failed(
    models_dir, uv, monkeypatch, command
):
    monkeypatch.setenv("FAKE_UV_FAILS", command)
    with engine.Deployment(models_dir) as deployment:
        assert not deployment


def test_deployment_shall_create_the_success_file_if_sqlmesh_applied_it(models_dir, uv):
    (models_dir / FAILED_FILE).touch()
    with engine.Deployment(models_dir):
        assert (models_dir / SUCCESS_FILE).exists()
        assert not (models_dir / FAILED_FILE).exists()


@pytest.mark.parametrize("command", ["migrate", "plan"])
def test_deployment_shall_create_the_failed_file_if_sqlmesh_failed(
    models_dir, uv, monkeypatch, command
):
    monkeypatch.setenv("FAKE_UV_FAILS", command)
    (models_dir / SUCCESS_FILE).touch()
    with engine.Deployment(models_dir):
        assert (models_dir / FAILED_FILE).exists()
        assert not (models_dir / SUCCESS_FILE).exists()


def test_deployment_shall_keep_the_copy_if_the_project_changes(models_dir, uv):
    with engine.Deployment(models_dir) as deployment:
        (models_dir / MODEL_FILE).write_text("SELECT 'changed' AS greeting")
        assert (Path(deployment) / MODEL_FILE).read_text() == MODEL


def test_deployment_shall_delete_the_copy_at_the_end(models_dir, uv):
    with engine.Deployment(models_dir) as deployment:
        pass
    assert not Path(deployment).exists()


def test_deployment_shall_delete_the_copy_on_an_error(models_dir, uv):
    with pytest.raises(RuntimeError), engine.Deployment(models_dir) as deployment:
        raise RuntimeError
    assert not Path(deployment).exists()


def test_deployment_shall_delete_the_copy_if_applying_it_fails(models_dir, monkeypatch):
    deployment = engine.Deployment(models_dir)
    # Without `uv` on `PATH`, starting SQLMesh raises an exception.
    monkeypatch.setenv("PATH", "")
    with pytest.raises(FileNotFoundError), deployment:
        pass
    assert not Path(deployment).exists()


def test_deployment_shall_run_sqlmesh_in_the_copy(models_dir, uv):
    with engine.Deployment(models_dir) as deployment:
        deployment.run()
        assert list(uv)[-1] == (Path(deployment), RUN)


def test_deployment_shall_run_sqlmesh_in_a_virtual_environment_of_the_copy(
    models_dir, tmp_path, monkeypatch
):
    sqlmesh = tmp_path / "bin" / "sqlmesh"
    sqlmesh.parent.mkdir()
    sqlmesh.write_text(FAKE_SQLMESH)
    sqlmesh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{sqlmesh.parent}:{os.environ['PATH']}")
    with engine.Deployment(models_dir) as deployment:
        prefixes = sqlmesh.with_suffix(".prefixes").read_text().splitlines()
        assert prefixes == [str(Path(deployment) / ".venv")] * 2


def test_deployment_shall_fail_if_the_models_volume_has_no_config_file(
    models_dir, uv, capsys
):
    (models_dir / CONFIG_FILE).unlink()
    # `Deployment` handles `NoSQLMeshConfig` itself, so that the engine keeps waiting
    # for the reload file.
    with engine.Deployment(models_dir) as deployment:
        assert not deployment
        assert (models_dir / FAILED_FILE).exists()
    assert "No sqlmesh project to deploy" in capsys.readouterr().err
    assert list(uv) == []


def test_deployment_shall_fail_if_the_models_volume_has_no_lock_file(
    models_dir, uv, capsys
):
    (models_dir / LOCK_FILE).unlink()
    with engine.Deployment(models_dir) as deployment:
        assert not deployment
        assert (models_dir / FAILED_FILE).exists()
    assert "uv.lock, pylock.toml, requirements.txt" in capsys.readouterr().err
    assert list(uv) == []


@pytest.mark.parametrize(
    ("lock_files", "locked_version"),
    [
        (("uv.lock", "pylock.toml", "requirements.txt"), "1.0"),
        (("pylock.toml", "requirements.txt"), "2.0"),
        (("requirements.txt",), "3.0"),
    ],
)
def test_create_venv_shall_install_only_the_pins_of_the_first_lock_file(
    locked_deployment, lock_files, locked_version
):
    project = Path(locked_deployment)
    for lock_file in {"uv.lock", "pylock.toml", "requirements.txt"} - {*lock_files}:
        (project / lock_file).unlink()
    locked_deployment._create_venv()
    assert _installed_packages(project) == {LOCKED_PACKAGE: locked_version}


def test_create_venv_shall_replace_an_existing_virtual_environment(locked_deployment):
    project = Path(locked_deployment)
    subprocess.run(["uv", "venv"], cwd=project, check=True)
    subprocess.run(["uv", "pip", "install", DEV_PACKAGE], cwd=project, check=True)
    assert DEV_PACKAGE in _installed_packages(project)
    locked_deployment._create_venv()
    assert _installed_packages(project) == {LOCKED_PACKAGE: "1.0"}


def test_create_venv_shall_raise_no_lock_file_if_only_a_pyproject_toml_exists(
    tmp_path, uv
):
    deployment = engine.Deployment(tmp_path)
    (Path(deployment) / "pyproject.toml").write_text(PYPROJECT)
    with deployment._directory, pytest.raises(engine.NoLockFile):
        deployment._create_venv()
    assert list(uv) == []


def test_deployment_shall_tell_whether_the_run_succeeded(models_dir, uv, monkeypatch):
    with engine.Deployment(models_dir) as deployment:
        assert deployment.run()
        monkeypatch.setenv("FAKE_UV_FAILS", "run")
        assert not deployment.run()


@pytest.mark.parametrize("command", ["migrate", "plan"])
def test_deployment_shall_not_run_sqlmesh_if_applying_the_project_failed(
    models_dir, uv, monkeypatch, command
):
    monkeypatch.setenv("FAKE_UV_FAILS", command)
    with engine.Deployment(models_dir) as deployment:
        assert not deployment.run()
        assert RUN not in [arguments for _, arguments in uv]


def test_deployment_shall_call_on_refresh_after_the_plan(models_dir, uv):
    refreshes = []
    with engine.Deployment(models_dir, lambda: refreshes.append(list(uv))):
        assert refreshes == [list(uv)]
        assert refreshes[0][-1][1] == PLAN


@pytest.mark.parametrize("command", ["migrate", "plan"])
def test_deployment_shall_not_call_on_refresh_if_sqlmesh_failed(
    models_dir, uv, monkeypatch, command
):
    monkeypatch.setenv("FAKE_UV_FAILS", command)
    refreshes = []
    with engine.Deployment(models_dir, lambda: refreshes.append(command)):
        assert refreshes == []


def test_deployment_shall_call_on_refresh_after_a_successful_run_only(
    models_dir, uv, monkeypatch
):
    refreshes = []
    with engine.Deployment(
        models_dir, lambda: refreshes.append(list(uv))
    ) as deployment:
        deployment.run()
        monkeypatch.setenv("FAKE_UV_FAILS", "run")
        deployment.run()
    assert [calls[-1][1] for calls in refreshes] == [PLAN, RUN]
    assert [len(calls) for calls in refreshes] == [len(DEPLOY), len(DEPLOY) + 1]


def test_loop_shall_discard_run_requests_received_before_it_starts(models_dir):
    reload_file = models_dir / RELOAD_FILE
    connection = FakeConnection(lambda _: reload_file.touch())
    connection.request_run()
    runs = []
    deployment = SimpleNamespace(project=models_dir, run=lambda: runs.append(None))
    engine.loop(connection, RUN_INTERVAL_S, deployment)
    assert runs == []


def test_loop_shall_discard_run_requests_received_during_a_run(models_dir):
    reload_file = models_dir / RELOAD_FILE
    connection = FakeConnection(
        FakeConnection.request_run, lambda _: reload_file.touch()
    )
    runs = []

    def run() -> None:
        runs.append(None)
        connection.request_run()

    deployment = SimpleNamespace(project=models_dir, run=run)
    engine.loop(connection, RUN_INTERVAL_S, deployment)
    assert len(runs) == 1


def test_main_shall_listen_for_run_requests(run_main, uv):
    connection = FakeConnection()
    run_main(connection)
    assert connection.statements[0] == f"LISTEN {engine.RUN_CHANNEL}"


def test_main_shall_notify_clients_after_a_successful_reload(run_main, uv):
    connection = FakeConnection()
    run_main(connection)
    assert connection.statements[1:] == [f"NOTIFY {engine.REFRESH}"]


def test_main_shall_not_notify_clients_after_a_failed_reload(run_main, uv, monkeypatch):
    monkeypatch.setenv("FAKE_UV_FAILS", "plan")
    connection = FakeConnection()
    run_main(connection)
    assert connection.statements == [f"LISTEN {engine.RUN_CHANNEL}"]


def test_main_shall_give_sqlmesh_the_password_without_newline(run_main, uv):
    run_main(FakeConnection())
    assert os.environ["PGPASSWORD"] == PASSWORD


def test_main_shall_reload_the_project_at_the_start(run_main, uv):
    run_main(FakeConnection())
    assert [arguments for _, arguments in uv] == DEPLOY


def test_main_shall_notify_clients_once_after_a_successful_run(run_main, uv):
    connection = FakeConnection(FakeConnection.request_run)
    run_main(connection)
    assert connection.statements[1:] == [f"NOTIFY {engine.REFRESH}"] * 2


def test_main_shall_not_notify_clients_after_a_failed_run(run_main, uv, monkeypatch):
    monkeypatch.setenv("FAKE_UV_FAILS", "run")
    connection = FakeConnection(FakeConnection.request_run)
    run_main(connection)
    assert connection.statements[1:] == [f"NOTIFY {engine.REFRESH}"]


def test_main_shall_wait_for_the_reload_file_after_a_failed_deployment(
    run_main, uv, monkeypatch
):
    monkeypatch.setenv("FAKE_UV_FAILS", "plan")
    run_main(FakeConnection(FakeConnection.request_run))
    assert [arguments for _, arguments in uv] == DEPLOY


def test_main_shall_run_on_a_run_request(run_main, uv):
    run_main(FakeConnection(FakeConnection.request_run))
    (project, _), *_, run = list(uv)
    assert run == (project, RUN)


def test_loop_shall_run_once_per_run_interval_without_run_requests(models_dir):
    run_interval_s = 0.05
    # Enough events for the polls during three run intervals.
    connection = FakeConnection(*[lambda _: None] * 40)
    runs_s = [time.monotonic()]

    def run() -> None:
        runs_s.append(time.monotonic())
        if len(runs_s) > 3:
            (models_dir / RELOAD_FILE).touch()

    deployment = SimpleNamespace(project=models_dir, run=run)
    engine.loop(connection, run_interval_s, deployment)
    intervals_s = [later - earlier for earlier, later in pairwise(runs_s)]
    assert len(intervals_s) == 3
    assert min(intervals_s) >= run_interval_s


def test_main_shall_discard_run_requests_received_during_a_reload(run_main, uv):
    connection = FakeConnection()
    connection.request_run()
    run_main(connection)
    assert RUN not in [arguments for _, arguments in uv]


def test_main_shall_reload_when_the_reload_file_appears(run_main, models_dir, uv):
    reload_file = models_dir / RELOAD_FILE
    run_main(FakeConnection(lambda _: reload_file.touch()))
    copies, commands = zip(*uv)
    assert list(commands) == DEPLOY * 2
    assert copies[0] != copies[-1]
    assert not reload_file.exists()


def test_main_shall_delete_the_copies_if_the_connection_fails(run_main, uv):
    run_main(FakeConnection(FakeConnection.request_run))
    assert not any(project.exists() for project, _ in uv)


def test_shall_exit_without_error_on_the_stop_signal(monkeypatch):
    # The engine reads its password first, so the signal arrives while it starts.
    monkeypatch.setattr(
        Path, "read_text", lambda *_: os.kill(os.getpid(), signal.SIGINT)
    )
    handler = signal.getsignal(signal.SIGINT)
    try:
        with pytest.raises(SystemExit) as exit_info:
            runpy.run_path(engine.__file__, run_name="__main__")
    finally:
        signal.signal(signal.SIGINT, handler)
    assert exit_info.value.code is None
