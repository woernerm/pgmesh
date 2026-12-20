#!/bin/bash
# Start PostgreSQL in the container `pgmesh-postgresql`.
#
# The init scripts run on every start, so that upgrades also change existing databases.
# The official entrypoint runs them only for a new database.
set -euo pipefail

# PostgreSQL needs the certificate and the key in separate files. It does not start if
# other users can read the key file.
umask 077
sed -n '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/p' \
    /run/secrets/domain_cert >/run/pgmesh/server.crt
sed -n '/-----BEGIN .*PRIVATE KEY-----/,/-----END .*PRIVATE KEY-----/p' \
    /run/secrets/domain_cert >/run/pgmesh/server.key

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    # The builtin locale keeps text indexes valid across glibc upgrades.
    initdb --locale-provider=builtin --builtin-locale=C.UTF-8 \
        --auth-local=peer --auth-host=scram-sha-256 --no-instructions
    echo "include '/usr/local/share/pgmesh/postgresql.conf'" >>"$PGDATA/postgresql.conf"
fi

# Listen on the Unix socket only, so that no client connects during the init scripts.
pg_ctl --wait \
    --options="-c listen_addresses='' -c cron.database_name='$PGDATABASE'" start

# Hide notices such as "already exists, skipping", which every start would log.
export PGOPTIONS="-c client_min_messages=warning"

# `CREATE DATABASE` has no `IF NOT EXISTS`. The database gets the builtin locale of
# `initdb`.
psql --dbname=postgres --quiet --set=ON_ERROR_STOP=1 --set=database="$PGDATABASE" <<'EOF'
SELECT format('CREATE DATABASE %I', :'database')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'database') \gexec
EOF

# Run the scripts of pgmesh first and the user's custom.sql last, so that each script
# can change what earlier scripts set.
for script in /usr/local/share/pgmesh/initdb/* /docker-entrypoint-initdb.d/* \
    /etc/pgmesh/custom.sql; do
    # An empty folder leaves its glob unexpanded, and custom.sql is optional.
    [ -f "$script" ] || continue
    case "$script" in
    *.sh) bash "$script" ;;
    *.sql) psql --quiet --set=ON_ERROR_STOP=1 --file="$script" ;;
    esac
done

pg_ctl --wait --mode=fast stop
exec postgres -c "cron.database_name=$PGDATABASE"
