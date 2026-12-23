#!/bin/bash
# Create the PostgreSQL data in `PGDATA` unless it exists. If the volume holds the data
# of the previous major version, upgrade a copy of it with `pg_upgrade`.
#
# `entrypoint.sh` runs this script on every start. `install.sh` runs it before it starts
# a new image, so that it can start the previous image again if the upgrade fails.
set -euo pipefail

[ -s "$PGDATA/PG_VERSION" ] && exit 0

old_bin=/usr/lib/postgresql/$((PG_MAJOR - 1))/bin
old_data=/var/lib/postgresql/$((PG_MAJOR - 1))/docker
# The data gets its final folder only when it is complete, so that a failed run leaves
# nothing behind that a later run would take for complete data.
version_dir=${PGDATA%/*}
new_dir=$version_dir.new
trap 'rm -rf "$new_dir"' EXIT

# pg_upgrade requires the same checksum setting as the old data. Before PostgreSQL 18,
# `initdb` created data without checksums by default.
options=()
if [ -s "$old_data/PG_VERSION" ] && grep --quiet "checksum version: *0$" \
    < <("$old_bin/pg_controldata" "$old_data"); then
    options+=(--no-data-checksums)
fi
# The builtin locale keeps text indexes valid across glibc upgrades.
initdb --pgdata="$new_dir/${PGDATA##*/}" --locale-provider=builtin \
    --builtin-locale=C.UTF-8 --auth-local=peer --auth-host=scram-sha-256 \
    --no-instructions "${options[@]}"
echo "include '/usr/local/share/pgmesh/postgresql.conf'" \
    >>"$new_dir/${PGDATA##*/}/postgresql.conf"

if [ -s "$old_data/PG_VERSION" ]; then
    # pg_upgrade puts its sockets and files into the current folder. Only
    # `entrypoint.sh` provides the server certificate, so the servers run without TLS.
    # pg_upgrade creates all roles again with their hashed passwords. Users keep their
    # passwords.
    cd /tmp
    pg_upgrade --old-bindir="$old_bin" --old-datadir="$old_data" \
        --new-bindir="/usr/lib/postgresql/$PG_MAJOR/bin" \
        --new-datadir="$new_dir/${PGDATA##*/}" \
        --old-options="-c ssl=off" \
        --new-options="-c ssl=off -c credcheck.encrypted_password_allowed=on \
            -c credcheck.password_change_first_login=off"
fi
mv --no-target-directory "$new_dir" "$version_dir"
