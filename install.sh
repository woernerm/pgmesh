#!/bin/bash
# Install or upgrade pgmesh for the current user.
#
# With `curl … | bash`, standard input holds this script. So `read` takes the answers
# from `/dev/tty`. A second run keeps the secrets and the link, so it asks only for the
# PostgreSQL version.
set -euo pipefail

# The release workflow replaces the placeholders.
repository=@REPOSITORY@
version=@VERSION@
config=~/.config/pgmesh
units=~/.config/containers/systemd/pgmesh

if [ "$(id -u)" -eq 0 ]; then
    echo "Run install.sh as the user who will own pgmesh, without sudo." >&2
    exit 1
fi

# An existing installation names its image in its quadlet.
installed_image=$(sed -n 's/^Image=//p' "$units/pgmesh-postgresql.container" \
    2>/dev/null) || true

# PGMESH_IMAGE allows a test of a local build.
if [ -n "${PGMESH_IMAGE:-}" ]; then
    image=$PGMESH_IMAGE
else
    # There is one image per PostgreSQL version, e.g. `0.1.0-pg19.0`. The newest comes
    # first, so that it is the default.
    mapfile -t postgres_versions < <(
        podman search --list-tags --limit 1000 --format '{{.Tag}}' "$repository" |
            sed -n "s/^$version-pg//p" | sort --version-sort --reverse
    )
    if [ ${#postgres_versions[@]} -eq 0 ]; then
        echo "Found no image of pgmesh $version in $repository." >&2
        exit 1
    fi
    # PostgreSQL cannot open the data of another major version. So a reinstallation
    # defaults to the newest image of the installed major version.
    installed_major=$(sed -n 's/.*-pg\([0-9]*\)\..*/\1/p' <<<"$installed_image")
    default=
    for i in "${!postgres_versions[@]}"; do
        echo "$((i + 1))) PostgreSQL ${postgres_versions[i]}"
        major=${postgres_versions[i]%%.*}
        if [ -z "$default" ] && [ "$major" = "$installed_major" ]; then
            default=$((i + 1))
        fi
    done
    default=${default:-1}
    choice=0
    until [[ $choice =~ ^[0-9]+$ ]] &&
        ((choice >= 1 && choice <= ${#postgres_versions[@]})); do
        read -rp "PostgreSQL version to install [$default]: " choice </dev/tty
        choice=${choice:-$default}
    done
    image=$repository:$version-pg${postgres_versions[choice - 1]}
fi

# While pgmesh is stopped, the new image prepares the data, e.g. upgrades it to a new
# major version of PostgreSQL. If that fails, the previous image starts again.
if [ -n "$installed_image" ]; then
    systemctl --user stop pgmesh-pod.service
    if ! podman run --rm --volume pgmesh:/var/lib/postgresql "$image" \
        pgmesh-create-data; then
        systemctl --user start pgmesh-pod.service
        podman rmi "$image" >/dev/null
        echo "The upgrade failed. pgmesh runs with $installed_image again." >&2
        exit 1
    fi
fi

mkdir -p "$config" "$units"

# Clients keep a copy of a self-signed certificate. So it is valid for 10 years.
if ! podman secret exists pgmesh_domain_cert; then
    read -rp "Files with the domain certificate and its key (empty: self-signed): " \
        -a cert_files </dev/tty
    if [ ${#cert_files[@]} -gt 0 ]; then
        cat "${cert_files[@]}"
    else
        openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc \
            -days 3650 -subj "/CN=$(hostname)" -addext "subjectAltName=DNS:$(hostname)" \
            -keyout - -out - 2>/dev/null
    fi | podman secret create pgmesh_domain_cert - >/dev/null
fi

# A link instead of a copy, so that the engine gets changes to the host's certificates
# on its next start.
if [ ! -L "$config/trusted_certs.pem" ]; then
    for bundle in /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt \
        /etc/ssl/ca-bundle.pem /etc/ssl/cert.pem; do
        [ -f "$bundle" ] && break
    done
    read -rp "File with the trusted certificates [$bundle]: " trusted_certs </dev/tty
    ln -s "$(realpath -es "${trusted_certs:-$bundle}")" "$config/trusted_certs.pem"
fi

podman secret exists pgmesh_sqlmesh_password ||
    openssl rand -hex 16 | podman secret create pgmesh_sqlmesh_password - >/dev/null

# The first `podman run` pulls the image.
podman run --rm "$image" cat /usr/local/share/pgmesh/defaults.env >"$config/defaults.env"
# uv and DuckDB need the proxy settings to download behind a proxy.
[ -f "$config/custom.env" ] || cat >"$config/custom.env" <<EOT
# Settings of pgmesh. They override defaults.env.
HTTP_PROXY=${HTTP_PROXY:-}
HTTPS_PROXY=${HTTPS_PROXY:-}
NO_PROXY=${NO_PROXY:-}
EOT

podman run --rm "$image" tar -c -C /usr/local/share/pgmesh/quadlets . | tar -x -C "$units"
sed -i "s|@IMAGE@|$image|" "$units"/*.container

loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user restart pgmesh-pod.service

. "$config/defaults.env"
. "$config/custom.env"

# uninstall.sh deletes the files listed in `help_files`.
echo "$PWD/pgmesh-help.txt" >>"$config/help_files"
cat >pgmesh-help.txt <<EOF
pgmesh
======

Connection
----------
Host: $(hostname)   Port: $PG_PORT   Database: $PG_DATABASE
TLS with the self-signed certificate: sslmode=verify-ca sslrootcert=<copy of server.crt>
TLS with a certificate of a public CA: sslmode=verify-full sslrootcert=system
TLS with a certificate of a private CA: sslmode=verify-full sslrootcert=<CA certificate>

Folders
-------
Settings and trusted certificates: $config
Quadlets: $units
PostgreSQL data: $(podman info --format '{{.Store.VolumePath}}')/pgmesh/_data

Commands
--------
Save the server certificate without its private key, e.g. for clients:
    podman exec pgmesh-postgresql cat /run/pgmesh/server.crt >server.crt
Log in as superuser:
    podman exec -it pgmesh-postgresql psql
Add a developer with a random password, which the command prints:
    podman exec pgmesh-postgresql psql -c 'CREATE ROLE john_doe LOGIN IN ROLE developer'
    openssl rand -hex 16 | tee /dev/stderr | sed p |
        podman exec -i pgmesh-postgresql psql -c '\password john_doe'
Back up:
    podman exec pgmesh-postgresql pgmesh-backup >backup.dump
Restore:
    podman exec -i pgmesh-postgresql pgmesh-restore <backup.dump
Copy a SQLMesh project into the models volume and apply it:
    podman cp ./my_project/. pgmesh-engine:/models
    podman exec pgmesh-engine touch /models/.reload
Show the logs:
    journalctl --user -u pgmesh-postgresql -u pgmesh-engine -f
EOF

# Every upgrade would otherwise leave the previous image on the disk.
podman images --quiet --filter "reference=${image%:*}" --filter "before=$image" |
    xargs --no-run-if-empty podman rmi >/dev/null

echo "pgmesh runs. See $PWD/pgmesh-help.txt."
