"""Tests of the podman secrets of pgmesh."""

import secrets


def test_shall_rotate_a_password_with_its_secret_and_a_restart(pod, passwords):
    old_password = passwords["sqlmesh"]
    passwords["sqlmesh"] = secrets.token_hex(16)
    pod.set_secret("sqlmesh_password", passwords["sqlmesh"])
    pod.stop()
    pod.start()

    assert pod.engine_can_log_in(passwords["sqlmesh"])
    assert not pod.engine_can_log_in(old_password)
