"""Fixtures that replace `uv`, the database and the folders of the engine container.

The engine creates virtual environments and runs SQLMesh with `uv`. A fake `uv` records
each call instead, so the tests need neither a network nor a database.
"""

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Self

import psycopg
import pytest

from engine import engine

# Records the folder and the arguments of each call. The SQLMesh command that the
# variable `FAKE_UV_FAILS` names fails.
FAKE_UV = """#!/bin/sh
printf '%s\\t%s\\n' "$(pwd)" "$*" >> "$0.calls"
case "$*" in *" sqlmesh ${FAKE_UV_FAILS:-none}"*) exit 1 ;; esac
"""
MODEL_FILE = "models/greeting.sql"
MODEL = "SELECT 'hello' AS greeting"
CONFIG_FILE = "config.py"
LOCK_FILE = "requirements.txt"
# Short enough to keep the tests fast, and long enough to let the events of a
# `FakeConnection` happen while the engine waits.
POLL_INTERVAL_S = 0.01


class FakeUv:
    """A script that replaces `uv` on `PATH`."""

    def __init__(self, bin_dir: Path):
        self._script = bin_dir / "uv"
        self._script.write_text(FAKE_UV)
        self._script.chmod(0o755)

    def __iter__(self) -> Iterator[tuple[Path, str]]:
        """Yield the folder and the arguments of each call so far."""
        calls = self._script.with_suffix(".calls")
        lines = calls.read_text().splitlines() if calls.exists() else []
        for line in lines:
            folder, arguments = line.split("\t")
            yield Path(folder), arguments


class FakeConnection:
    """A database connection that replaces a psycopg connection.

    Each time that the engine waits for notifications and none is pending, the next of
    the given events happens. An event is a function that takes the connection. When no
    event is left, the connection fails, which ends `engine.main()`.
    """

    def request_run(self) -> None:
        """Send `pgmesh_run`, as a client would."""
        self.notifications.append(psycopg.Notify(engine.RUN_CHANNEL, "", 0))

    def execute(self, statement: str) -> None:
        self.statements.append(statement)

    def notifies(
        self, *, timeout: float, stop_after: int | None = None
    ) -> Iterator[psycopg.Notify]:
        """Yield the pending notifications, or else those of the next event.

        Like psycopg, it may yield more than `stop_after` notifications, and returns at
        once for a timeout of 0 or less.
        """
        if timeout > 0 and not self.notifications:
            if not self._events:
                raise psycopg.OperationalError("The connection was lost.")
            self._events.pop(0)(self)
            if not self.notifications:
                time.sleep(timeout)
        while self.notifications:
            yield self.notifications.pop(0)

    def __init__(self, *events: Callable[["FakeConnection"], None]):
        self.statements: list[str] = []
        self.notifications: list[psycopg.Notify] = []
        self._events = list(events)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exception: object) -> None:
        pass


@pytest.fixture(autouse=True)
def no_active_venv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the virtual environment that `uv run pytest` activates.

    Otherwise, `uv pip sync` would replace the packages in pgmesh's own environment.
    `UV_PYTHON` would have the same effect if it names the Python of that environment.
    """
    for variable in ("VIRTUAL_ENV", "UV_PYTHON"):
        monkeypatch.delenv(variable, raising=False)


@pytest.fixture
def models_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a models volume with a project, and let the engine use it."""
    models_dir = tmp_path / "models"
    (models_dir / MODEL_FILE).parent.mkdir(parents=True)
    (models_dir / MODEL_FILE).write_text(MODEL)
    (models_dir / CONFIG_FILE).touch()
    (models_dir / LOCK_FILE).touch()
    monkeypatch.setattr(engine, "MODELS", models_dir)
    monkeypatch.setattr(engine, "POLL_INTERVAL_S", POLL_INTERVAL_S)
    return models_dir


@pytest.fixture
def uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeUv:
    """Put a fake `uv` first on `PATH`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return FakeUv(bin_dir)
