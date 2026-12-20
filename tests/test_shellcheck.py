"""Tests that check the shell scripts of pgmesh with ShellCheck."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPTS = sorted([*ROOT.glob("*.sh"), *ROOT.glob("postgresql/**/*.sh")])


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_shall_have_no_shellcheck_warnings(script: Path):
    # Notes of the levels info and style point out no defects, e.g. on files that exist
    # only after the installation.
    result = subprocess.run(
        ["shellcheck", "--severity=warning", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout
