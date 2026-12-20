"""Tests of the PostgreSQL data on the volume `pgmesh`."""


def test_shall_keep_the_data_after_a_restart(pod):
    # An image that keeps `PGDATA` outside of the volume loses the data, e.g. the
    # official image of PostgreSQL 17, whose own volume replaces the folder.
    pod.psql("CREATE TABLE restart_check AS SELECT 'kept' AS state")
    pod.stop()
    pod.start()
    assert pod.psql("SELECT state FROM restart_check").stdout.strip() == "kept"
