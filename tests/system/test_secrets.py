"""Tests of the podman secrets of pgmesh."""

import secrets

import psycopg
import pytest


def test_shall_rotate_a_password_with_its_secret_and_a_restart(pod, connect, passwords):
    old_password = passwords["sqlmesh"]
    passwords["sqlmesh"] = secrets.token_hex(16)
    pod.set_secret("sqlmesh_password", passwords["sqlmesh"])
    pod.stop()
    pod.start()

    connect("sqlmesh")
    with pytest.raises(
        psycopg.OperationalError, match="password authentication failed"
    ):
        connect("sqlmesh", password=old_password)
