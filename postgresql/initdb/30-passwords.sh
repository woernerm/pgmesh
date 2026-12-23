#!/bin/bash
# Set the password of `sqlmesh` from its secret. psql's `\password` hashes the password
# before it sends it. So the password appears neither in the server log nor in the query
# statistics.
set -euo pipefail

# `\password` asks for the password twice.
sed p /run/secrets/sqlmesh_password | psql --quiet \
    --command='SET credcheck.encrypted_password_allowed = on' \
    --command='\password sqlmesh'
