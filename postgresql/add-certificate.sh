#!/bin/bash
# Register the client certificate of a role, and replace its previous certificate:
#     pgmesh-add-certificate john_doe <postgresql.crt
set -euo pipefail

role=$1
cert=$(openssl x509)

# Without `CA:FALSE`, a developer could use the certificate as a CA and create
# certificates for other roles.
details=$(openssl x509 -noout -subject -ext basicConstraints <<<"$cert")
if [[ $details != "subject=CN=$role"$'\n'*CA:FALSE ]]; then
    echo "The certificate must have the subject CN=$role and contain CA:FALSE." >&2
    exit 1
fi

# A major upgrade of PostgreSQL replaces `PGDATA`. So the files are outside of it.
mkdir -p /var/lib/postgresql/client_certs
cd /var/lib/postgresql/client_certs
echo "$cert" >"$role.crt"
cat ./*.crt >all.pem
echo "ssl_ca_file = '$PWD/all.pem'" >postgresql.conf
pg_ctl reload --silent
