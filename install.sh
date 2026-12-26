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
hostname=$(hostname)
# The first start initializes the database, which takes longer than later starts.
start_timeout_s=120

# Escape codes would garble the output in a file or a pipe.
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    bold=$'\e[1m' blue=$'\e[1;34m' green=$'\e[1;32m' red=$'\e[1;31m' reset=$'\e[0m'
else
    bold='' blue='' green='' red='' reset=''
fi

step() {
    echo
    echo "$blue==>$reset $bold$1$reset"
}

fail() {
    echo "${red}Error:$reset $1" >&2
    exit 1
}

# Print the path that the user enters, or the default if the answer is empty. Ask again
# while the path names no readable file. `read` does not expand `~`, so this does.
ask_file() {
    local path
    while true; do
        read -rp "    $1" path </dev/tty
        path=${path:-${2:-}}
        path=${path/#\~/$HOME}
        if [ -z "$path" ] || [ -r "$path" ]; then
            echo "$path"
            return
        fi
        echo "    Cannot read $path." >&2
    done
}

[ "$(id -u)" -ne 0 ] || fail "Run install.sh as the user who will own pgmesh, without sudo."

echo "${bold}pgmesh $version$reset: The self-hosted data warehouse. Query like nobody's billing."
echo
echo "This script installs or upgrades pgmesh for the user $USER, in:"
echo "    $config"
echo "    $units"
echo "Press Enter to accept the default answer in [brackets]."

# An existing installation names its image in its quadlet.
installed_image=$(sed -n 's/^Image=//p' "$units/pgmesh-postgresql.container" \
    2>/dev/null) || true

# PGMESH_IMAGE allows a test of a local build.
if [ -n "${PGMESH_IMAGE:-}" ]; then
    image=$PGMESH_IMAGE
else
    step "PostgreSQL version"
    # The newest PostgreSQL version comes first, so that it is the default. `awk` keeps
    # only the newest build of each version, e.g. `19.0-20270115`.
    mapfile -t postgres_versions < <(
        podman search --list-tags --limit 1000 --format '{{.Tag}}' "$repository" |
            sed -n "s/^$version-pg//p" | sort --version-sort --reverse |
            awk -F- '!seen[$1]++'
    )
    [ ${#postgres_versions[@]} -gt 0 ] ||
        fail "Found no image of pgmesh $version in $repository."
    # PostgreSQL cannot open the data of another major version. So a reinstallation
    # defaults to the newest image of the installed major version.
    installed_major=$(sed -n 's/.*-pg\([0-9]*\)\..*/\1/p' <<<"$installed_image")
    default=
    for i in "${!postgres_versions[@]}"; do
        echo "    $((i + 1))) PostgreSQL ${postgres_versions[i]%-*}"
        major=${postgres_versions[i]%%.*}
        if [ -z "$default" ] && [ "$major" = "$installed_major" ]; then
            default=$((i + 1))
        fi
    done
    default=${default:-1}
    choice=0
    until [[ $choice =~ ^[0-9]+$ ]] &&
        ((choice >= 1 && choice <= ${#postgres_versions[@]})); do
        read -rp "    Enter a number [$default]: " choice </dev/tty
        choice=${choice:-$default}
    done
    image=$repository:$version-pg${postgres_versions[choice - 1]}
fi

# While pgmesh is stopped, the new image prepares the data, e.g. upgrades it to a new
# major version of PostgreSQL. If that fails, the previous image starts again.
if [ -n "$installed_image" ]; then
    step "Preparing the database for $image"
    systemctl --user stop pgmesh-pod.service
    if ! podman run --rm --volume pgmesh:/var/lib/postgresql "$image" \
        pgmesh-create-data; then
        systemctl --user start pgmesh-pod.service
        podman rmi "$image" >/dev/null
        fail "The upgrade failed. pgmesh runs with $installed_image again."
    fi
fi

mkdir -p "$config" "$units"

# Clients keep a copy of a self-signed certificate. So it is valid for 10 years.
if ! podman secret exists pgmesh_domain_cert; then
    step "TLS certificate"
    echo "    PostgreSQL encrypts connections with a certificate for $hostname."
    echo "    Press Enter to create a self-signed certificate."
    cert_file=$(ask_file "Certificate file, e.g. fullchain.pem: ")
    if [ -n "$cert_file" ]; then
        # A single file may contain both the certificate and its key.
        key_file=
        while ! grep -q 'PRIVATE KEY-----' "$cert_file" ${key_file:+"$key_file"}; do
            key_file=$(ask_file "Private key file, e.g. privkey.pem: ")
        done
        pem=$(cat "$cert_file" ${key_file:+"$key_file"})
    else
        pem=$(openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc \
            -days 3650 -subj "/CN=$hostname" -addext "subjectAltName=DNS:$hostname" \
            -keyout - -out - 2>/dev/null)
    fi
    podman secret create pgmesh_domain_cert - <<<"$pem" >/dev/null
fi

# A link instead of a copy, so that the engine gets changes to the host's certificates
# on its next start.
if [ ! -L "$config/trusted_certs.pem" ]; then
    step "Trusted CA certificates"
    detected=
    for bundle in /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt \
        /etc/ssl/ca-bundle.pem /etc/ssl/cert.pem; do
        [ -f "$bundle" ] && detected=$bundle && break
    done
    echo "    SQLMesh checks HTTPS servers against these certificates. Behind a proxy"
    echo "    that intercepts TLS, the file must contain the certificate of the proxy."
    trusted_certs=$(ask_file \
        "CA certificates file ${detected:+[detected: $detected]}: " "$detected")
    ln -s "$(realpath -es "$trusted_certs")" "$config/trusted_certs.pem"
fi

# Only a first installation has no custom.env. Clients would need quotes for other
# names, and `.` would split a name with a space when it reads custom.env.
if [ ! -f "$config/custom.env" ]; then
    step "Database name"
    echo "    Lowercase letters, digits and underscores, starting with a letter."
    database=
    until [[ $database =~ ^[a-z][a-z0-9_]{0,62}$ ]]; do
        read -rp "    Database name [pgmesh]: " database </dev/tty
        database=${database:-pgmesh}
    done
fi

step "Installing $image"
podman secret exists pgmesh_sqlmesh_password ||
    openssl rand -hex 16 | podman secret create pgmesh_sqlmesh_password - >/dev/null

# The first `podman run` pulls the image.
podman run --rm "$image" cat /usr/local/share/pgmesh/defaults.env >"$config/defaults.env"
# uv and DuckDB need the proxy settings to download behind a proxy. The database name
# stays in custom.env even if it is the default, so that a new default in defaults.env
# does not switch an existing installation to a new, empty database.
[ -f "$config/custom.env" ] || cat >"$config/custom.env" <<EOT
# Settings of pgmesh. They override defaults.env.
PG_DATABASE=$database
HTTP_PROXY=${HTTP_PROXY:-}
HTTPS_PROXY=${HTTPS_PROXY:-}
NO_PROXY=${NO_PROXY:-}
EOT
# The proxy settings may contain a password.
chmod 600 "$config/custom.env"

podman run --rm "$image" tar -c -C /usr/local/share/pgmesh/quadlets . | tar -x -C "$units"
sed -i "s|@IMAGE@|$image|" "$units"/*.container

. "$config/defaults.env"
. "$config/custom.env"

# uninstall.sh deletes the files listed in `help_files`.
echo "$PWD/pgmesh-help.txt" >>"$config/help_files"
# A second run does not ask for the certificate. So the cheat sheet derives the client
# settings from the certificate in the secret.
cert=$(podman secret inspect --showsecret --format '{{.SecretData}}' pgmesh_domain_cert |
    sed -n '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/p')
subject=$(openssl x509 -noout -subject <<<"$cert")
issuer=$(openssl x509 -noout -issuer <<<"$cert")
# `verify-full` requires that clients connect with a name that the certificate contains.
# A wildcard name is no host name.
cert_host=$(openssl x509 -noout -ext subjectAltName <<<"$cert" | grep -o 'DNS:[^,]*' |
    awk -F: '!/\*/ && !n++ { print $2 }') || true
cert_host=${cert_host:-$hostname}
if [ "${subject#subject=}" = "${issuer#issuer=}" ]; then
    sslmode=verify-ca sslrootcert=server.crt
    tls_note="Clients need a copy of the self-signed certificate to verify that they
  connect to pgmesh. Save the copy to server.crt:
    podman exec pgmesh-postgresql cat /run/pgmesh/server.crt >server.crt"
# Without `-CAfile`, `openssl verify` checks against the certificates that the host
# trusts, which usually are those of the public CAs.
elif openssl verify -untrusted <(echo "$cert") <(echo "$cert") >/dev/null 2>&1; then
    sslmode=verify-full sslrootcert=system
    tls_note="sslrootcert=system requires libpq 16 or newer."
else
    sslmode=verify-full sslrootcert=ca.crt
    tls_note="ca.crt is a file with the certificate of the CA that issued the certificate
  of pgmesh."
fi

# The URL of the GitHub repository matches the image's path on ghcr.io.
releases=https://github.com/${repository#ghcr.io/}/releases
cat >pgmesh-help.txt <<EOF
pgmesh $version cheat sheet
════════════════════════════════════════════════════════════════════════════════

CONNECT
  Host       $cert_host
  Port       $PG_PORT
  Database   $PG_DATABASE
  TLS        sslmode=$sslmode sslrootcert=$sslrootcert channel_binding=require

  $tls_note

  Connect with psql:
    psql "postgresql://john_doe@$cert_host:$PG_PORT/$PG_DATABASE?sslmode=$sslmode&sslrootcert=$sslrootcert&channel_binding=require"

USERS
  Add the developer john_doe with a random password, which the command prints. For
  a role that only reads the prod environment, replace developer with viewer:
    openssl rand -hex 16 | tee /dev/stderr |
        sed "s/.*/CREATE ROLE john_doe LOGIN IN ROLE developer PASSWORD '&';/" |
        podman exec -i pgmesh-postgresql psql

  Before john_doe can run queries, john_doe must connect and replace this password with
  one of at least 8 characters:
    SET ROLE NONE;
    ALTER ROLE john_doe PASSWORD 'new password';

  After 10 wrong passwords, a user is locked. Restart pgmesh (see SERVICE) to unlock
  all users.

  Remove john_doe:
    podman exec pgmesh-postgresql psql -c \\
        'REASSIGN OWNED BY john_doe TO sqlmesh; DROP OWNED BY john_doe; DROP ROLE john_doe'
    podman exec pgmesh-postgresql rm -f /var/lib/postgresql/client_certs/john_doe.crt
  Then restart pgmesh (see SERVICE) to close the open connections of john_doe.

  You can also require a client certificate from john_doe, in addition to the password.
  john_doe creates it and sends you the file postgresql.crt. The file postgresql.key is
  secret and must stay on the computer of john_doe.

  Create the certificate on Linux:
    mkdir -p ~/.postgresql && cd ~/.postgresql
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 3650 \\
        -subj /CN=john_doe -addext basicConstraints=CA:FALSE \\
        -keyout postgresql.key -out postgresql.crt

  Create the certificate on Windows, in Git Bash:
    mkdir -p "\$APPDATA/postgresql" && cd "\$APPDATA/postgresql"
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 3650 \\
        -subj //CN=john_doe -addext basicConstraints=CA:FALSE \\
        -keyout postgresql.key -out postgresql.crt

  Register the certificate, then require it. Until it is registered, logins may fail:
    podman exec -i pgmesh-postgresql pgmesh-add-certificate john_doe <postgresql.crt
    podman exec pgmesh-postgresql psql -c 'GRANT requires_certificate TO john_doe'

  Require no certificate anymore:
    podman exec pgmesh-postgresql psql -c 'REVOKE requires_certificate FROM john_doe'

  Log in as superuser:
    podman exec -it pgmesh-postgresql psql

SQLMESH PROJECT
  Copy the project in the current folder to pgmesh and apply it:
    podman cp ./. pgmesh-engine:/models
    podman exec pgmesh-engine touch /models/.reload

  Follow the log of the engine:
    journalctl --user -u pgmesh-engine -f

SERVICE
  Show the status:
    systemctl --user status pgmesh-pod

  Restart, e.g. after a change to custom.env:
    systemctl --user restart pgmesh-pod

  Follow the logs of PostgreSQL and the engine:
    journalctl --user -u 'pgmesh-*' -f

FILES
  Your settings    $config/custom.env
  Your SQL script  $config/custom.sql (optional, runs at every start)
  Defaults         $config/defaults.env (upgrades replace it)
  Quadlets         $units
  Database         $(podman info --format '{{.Store.VolumePath}}')/pgmesh/_data

UPGRADE AND UNINSTALL
  Upgrade pgmesh or PostgreSQL:
    curl -fsSL $releases/latest/download/install.sh | bash

  Uninstall pgmesh. The script asks before it deletes any data:
    curl -fsSL $releases/download/$version/uninstall.sh | bash
EOF

step "Starting pgmesh"
loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user restart pgmesh-pod.service

# PostgreSQL listens on TCP only after its init scripts. `pg_hba.conf` rejects the user
# `postgres` over TCP and logs an error, but `sqlmesh` stops at the password request.
deadline_s=$((SECONDS + start_timeout_s))
until podman exec pgmesh-postgresql pg_isready --quiet --host=localhost \
    --username=sqlmesh 2>/dev/null; do
    ((SECONDS < deadline_s)) ||
        fail "PostgreSQL is not reachable after $start_timeout_s s. Show the logs with:
    journalctl --user -u pgmesh-postgresql"
    sleep 1
done

# The person who installs pgmesh usually develops models as well. Without a terminal,
# e.g. in an automated installation, the cheat sheet shows how to add a developer later.
# `pg_has_role()` is true for superusers as well, so they are excluded.
has_developer=$(podman exec pgmesh-postgresql psql --tuples-only --no-align --command \
    "SELECT EXISTS (SELECT FROM pg_roles WHERE rolcanlogin AND NOT rolsuper
        AND pg_has_role(oid, 'developer', 'MEMBER'))")
if [ "$has_developer" = f ] && { : </dev/tty; } 2>/dev/null; then
    step "Developer"
    echo "    pgmesh has no developer yet. Lowercase letters, digits and underscores,"
    echo "    starting with a letter."
    # The pattern rules out quotes, so the name is safe in the SQL statements below.
    developer=
    until [[ $developer =~ ^[a-z][a-z0-9_]{0,62}$ ]] &&
        [ "$(podman exec pgmesh-postgresql psql --tuples-only --no-align --command \
            "SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$developer')")" = t ]
    do
        [ -z "$developer" ] || echo "    The name is invalid or taken."
        read -rp "    Developer name [$USER]: " developer </dev/tty
        developer=${developer:-$USER}
    done
    while true; do
        read -rsp "    Password (at least 8 characters): " password </dev/tty
        echo
        read -rsp "    Repeat the password: " repeated </dev/tty
        echo
        [ ${#password} -lt 8 ] || [ "$password" != "$repeated" ] || break
        echo "    The passwords are too short or differ."
    done
    # Other users of the host can see the arguments of a command, but not its standard
    # input. Developers who choose their password here need not change it again.
    quote=\'
    podman exec -i pgmesh-postgresql psql --quiet --set=ON_ERROR_STOP=1 <<EOF
CREATE ROLE $developer LOGIN IN ROLE developer
    PASSWORD '${password//$quote/$quote$quote}';
ALTER ROLE $developer RESET credcheck_internal.force_change_password;
EOF
fi

# Every upgrade would otherwise leave the previous image on the disk.
podman images --quiet --filter "reference=${image%:*}" --filter "before=$image" |
    xargs --no-run-if-empty podman rmi >/dev/null

echo
echo "${green}pgmesh is running$reset on $hostname, port $PG_PORT, database $PG_DATABASE."
echo "View the cheat sheet with:"
echo "    cat $PWD/pgmesh-help.txt"
