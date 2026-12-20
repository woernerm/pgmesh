"""Tests of `dev.sh`, which runs pgmesh from the working tree.

The test runs `dev.sh` as a developer would. pytest collects `tests/dev` before
`tests/system`, whose pod has the same name.
"""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests.system.pod import CONTAINER, ENGINE, POD, VOLUMES, Pod, existing_object

ROOT = Path(__file__).parents[2]
# `dev.sh` builds the image, which takes long without the build cache.
TIMEOUT_S = 1800
READINESS_CHECKS = (
    ["podman", "exec", ENGINE, "true"],
    ["podman", "exec", CONTAINER, "pg_isready", "--quiet"],
)


@pytest.mark.timeout(TIMEOUT_S)
def test_shall_run_the_pod_until_ctrl_c_and_keep_the_volumes(tmp_path: Path):
    if existing := existing_object():
        pytest.skip(f"The {existing} exists. The test would remove it.")
    log = tmp_path / "dev.log"
    # A new session, so that the signal reaches all processes, as Ctrl+C would.
    dev = subprocess.Popen(
        [ROOT / "dev.sh"],
        stdout=log.open("w"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        while any(_fails(check) for check in READINESS_CHECKS):
            assert dev.poll() is None, log.read_text()
            time.sleep(1)
        os.killpg(dev.pid, signal.SIGINT)
        dev.wait(timeout=60)
        assert _fails(["podman", "pod", "exists", POD]), log.read_text()
        assert not any(_fails(["podman", "volume", "exists", v]) for v in VOLUMES)
    finally:
        if dev.poll() is None:
            os.killpg(dev.pid, signal.SIGKILL)
        Pod(ROOT / ".dev").remove()


def _fails(command: list[str]) -> bool:
    """Run `command`, and return whether it failed."""
    return subprocess.run(command, check=False, capture_output=True).returncode != 0
