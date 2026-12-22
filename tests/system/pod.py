"""Classes that run a throwaway pgmesh pod.

The tests start the pod with the podman commands that systemd would run for the
quadlets. So the tests check the quadlets as well, and need no user-systemd. `dev.sh`
starts the pod for local debugging with this module as well.
"""

import os
import re
import shlex
import string
import subprocess
import time
from pathlib import Path

QUADLETS_DIR = Path(__file__).parents[2] / "quadlets"
QUADLET_GENERATOR = "/usr/libexec/podman/quadlet"
# Quadlet suffixes in the order in which systemd starts their units.
START_ORDER = (".volume", ".pod", ".container")
DROPPED_OPTIONS = {
    # Both need systemd as the parent process of podman.
    "--cgroups=split",
    "--sdnotify=conmon",
    # Keeps a container that fails to start, so that its logs remain readable.
    "--rm",
}
POD = "pgmesh"
VOLUMES = ("pgmesh", "pgmesh-models")
CONTAINER = "pgmesh-postgresql"
ENGINE = "pgmesh-engine"
DATA_DIR = "/var/lib/postgresql"
# Where an administrator adds drop-ins to the quadlets, relative to the home folder.
DROP_INS_DIR = ".config/containers/systemd"
SECRET_PREFIX = "pgmesh_"
SECRETS = ("domain_cert", "sqlmesh_password")
TIMEOUT_S = 60
# `pg_hba.conf` rejects `postgres` over TCP and logs an error. `sqlmesh` needs a
# password, and PostgreSQL logs nothing if a client quits at the password request.
READINESS_CHECK = ("pg_isready", "--host=localhost", "--username=sqlmesh")
# Print only query results and stop at the first error, so tests can compare stdout.
PSQL_OPTIONS = (
    "--no-psqlrc",
    "--quiet",
    "--tuples-only",
    "--no-align",
    "--set=ON_ERROR_STOP=1",
)


class Pod:
    """A throwaway pgmesh pod with its configuration in `home/.config/pgmesh`."""

    def _settings(self) -> dict[str, str]:
        """Return the settings of `defaults.env`, overridden by `custom.env`."""
        settings = {}
        for file_name in ("defaults.env", "custom.env"):
            lines = (self._home / ".config/pgmesh" / file_name).read_text().splitlines()
            assignments = [line for line in lines if not line.startswith("#")]
            settings |= dict(line.split("=", 1) for line in assignments if line)
        return settings

    def _command(self, unit: str, line: str) -> list[str]:
        """Expand `line` of `unit` as systemd would, and split it into arguments."""
        specifiers = {
            "%h": str(self._home),
            "%t": str(self._runtime_dir),
            "%N": unit.removesuffix(".service"),
            "%n": unit,
        }
        line = re.sub(r"%[htNn]", lambda specifier: specifiers[specifier[0]], line)
        line = string.Template(line).substitute(self._settings())
        return [arg for arg in shlex.split(line) if arg not in DROPPED_OPTIONS]

    def _run(self, unit: str, content: str, *keys: str) -> None:
        """Run the commands of `unit` under `keys`, e.g. `ExecStart`, like systemd."""
        for key in keys:
            for line in re.findall(rf"^{key}=(.+)$", content, flags=re.MULTILINE):
                # systemd ignores the failure of a command with the prefix `-`.
                subprocess.run(
                    self._command(unit, line.removeprefix("-")),
                    check=not line.startswith("-"),
                    timeout=TIMEOUT_S,
                )

    def start(self) -> None:
        """Start the pod, and wait until PostgreSQL accepts connections over TCP."""
        for unit, content in self._units.items():
            self._run(unit, content, "ExecStartPre", "ExecStart")
        deadline_s = time.monotonic() + TIMEOUT_S
        while self.exec(*READINESS_CHECK).returncode:
            if time.monotonic() > deadline_s:
                logs = subprocess.run(
                    ["podman", "logs", CONTAINER],
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                raise TimeoutError(f"PostgreSQL did not start:\n{logs.stdout.decode()}")
            time.sleep(0.5)
        # The engine exits if PostgreSQL is not ready, and systemd would start it again.
        self.restart(ENGINE)

    def restart(self, container: str) -> None:
        """Stop and start `container`, as `systemctl restart` would."""
        unit = f"{container}.service"
        keys = ("ExecStop", "ExecStopPost", "ExecStartPre", "ExecStart")
        self._run(unit, self._units[unit], *keys)

    def restart_after_failure(self, container: str) -> None:
        """Wait until `container` exits, and start it again if systemd would do so."""
        exit_code = subprocess.run(
            ["podman", "wait", container],
            check=True,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
        ).stdout.strip()
        unit = self._units[f"{container}.service"]
        if exit_code != "0" and "Restart=on-failure" in unit.splitlines():
            self.restart(container)

    def stop(self) -> None:
        """Stop the pod and remove its containers."""
        for unit, content in reversed(self._units.items()):
            self._run(unit, content, "ExecStop", "ExecStopPost")

    def remove(self) -> None:
        """Stop the pod and remove its containers, volumes and secrets."""
        self.stop()
        subprocess.run(["podman", "volume", "rm", "--force", *VOLUMES], check=True)
        secrets = [SECRET_PREFIX + name for name in SECRETS]
        subprocess.run(["podman", "secret", "rm", "--ignore", *secrets], check=True)

    def set_secret(self, name: str, content: str) -> None:
        """Create or replace the podman secret `pgmesh_<name>`."""
        subprocess.run(
            ["podman", "secret", "create", "--replace", SECRET_PREFIX + name, "-"],
            input=content.encode(),
            check=True,
            capture_output=True,
        )

    def exec(
        self, *command: str, stdin: str = "", container: str = CONTAINER
    ) -> subprocess.CompletedProcess[str]:
        """Run `command` in `container` as `postgres`."""
        return subprocess.run(
            ["podman", "exec", "--interactive", container, *command],
            input=stdin,
            check=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
        )

    def psql(self, sql: str) -> subprocess.CompletedProcess[str]:
        """Run `sql` as `postgres` over the Unix socket, as an administrator would."""
        return self.exec("psql", *PSQL_OPTIONS, stdin=sql)

    def engine_can_log_in(self, password: str) -> bool:
        """Return whether `sqlmesh` can log in with `password` from the engine."""
        login = ("env", f"PGPASSWORD={password}", "psql", "--command=SELECT")
        return self.exec(*login, container=ENGINE).returncode == 0

    def __init__(self, home: Path):
        self._home = home
        self._runtime_dir = home / "run"
        self._runtime_dir.mkdir(exist_ok=True)
        self._units = _units(home / DROP_INS_DIR)


def existing_object() -> str | None:
    """Return the first object of a pgmesh instance that exists, e.g. `volume pgmesh`."""
    objects = [("pod", POD)] + [("volume", name) for name in VOLUMES]
    objects += [("secret", SECRET_PREFIX + name) for name in SECRETS]
    for kind, name in objects:
        if (
            subprocess.run(["podman", kind, "exists", name], check=False).returncode
            == 0
        ):
            return f"{kind} {name}"
    return None


def _units(drop_ins_dir: Path) -> dict[str, str]:
    """Generate the systemd units from the quadlets and the drop-ins in `drop_ins_dir`.

    The quadlets that `install.sh` puts into `drop_ins_dir` replace those of the working
    tree, as the generator takes a quadlet from the first folder that contains it.
    Return the contents of the units by their names, in the order of their start.
    """
    generator = subprocess.run(
        [QUADLET_GENERATOR, "-dryrun", "-user"],
        env=os.environ | dict(QUADLET_UNIT_DIRS=f"{drop_ins_dir}:{QUADLETS_DIR}"),
        capture_output=True,
        text=True,
        check=True,
    )
    names_and_contents = re.split(r"^---(.+)---$", generator.stdout, flags=re.MULTILINE)
    units = zip(names_and_contents[1::2], names_and_contents[2::2])
    return dict(
        sorted(units, key=lambda unit: START_ORDER.index(_quadlet_suffix(unit[1])))
    )


def _quadlet_suffix(content: str) -> str:
    """Return the suffix of the quadlet that the unit `content` was generated from."""
    return Path(re.search(r"^SourcePath=(.+)$", content, flags=re.MULTILINE)[1]).suffix
