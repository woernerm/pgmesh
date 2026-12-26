<h3 align="center">
    <img src="data/readme/logo.svg" alt="pgmesh logo" width="25%" /><br>
    pgmesh
</h3>

<p align="center"><strong>Fresh data for peanuts.</strong></p>

<p align="center">
    <a href="#introduction">Introduction</a> •
    <a href="#installation">Installation</a> •
    <a href="#manage-developers">Manage Developers</a>
</p>

## Introduction

pgmesh runs [PostgreSQL](https://www.postgresql.org/) and
[SQLMesh](https://sqlmesh.readthedocs.io/en/stable/) in two Podman containers on Linux.
It deploys your model changes to the database on request and runs your models on a
schedule. It works in restricted networks, e.g. behind a corporate proxy that intercepts
TLS or, with some preparation, without internet access. It also suits individuals and
small teams who do not want to pay for a data platform, whether at work or at home.

## Installation

You need a 64-bit Linux with systemd and [Podman](https://podman.io/) 5 or newer. Simply 
run 
```sh
curl -fsSL https://github.com/woernerm/pgmesh/releases/latest/download/install.sh | bash
```
as your normal user, without `sudo`, and follow the intructions on the screen. After the 
installation completes, the script leaves you with a `pgmesh-help.txt` file, which 
explains important commands and how to connect to the database.

### Your SQLMesh project

Avoid using `sqlmesh[postgres]` as dependency. Instead, use `sqlmesh` and 
`psycopg2-binary` separately. 

You can copy and apply the project to pgmesh like this:

```sh
podman cp ./. pgmesh-engine:/models
podman exec pgmesh-engine touch /models/.reload
```

## Manage Developers

Developers log in with a password. For more security, you can also require a client
certificate, which is a file on the developer's computer. By default, nobody needs one.
Replace `john_doe` in all commands with the name of the developer.

### Add New Developer

Create the developer with a random password, which the command prints:

```sh
openssl rand -hex 16 | tee /dev/stderr |
    sed "s/.*/CREATE ROLE john_doe LOGIN IN ROLE developer PASSWORD '&';/" |
    podman exec -i pgmesh-postgresql psql
```

Tell the developer the password. The developer must replace it after the first login:

```sql
SET ROLE NONE;
ALTER ROLE john_doe PASSWORD 'new password';
```

### Remove Developer

Remove the developer and restart pgmesh to close open connections:

```sh
podman exec pgmesh-postgresql psql -c \
    'REASSIGN OWNED BY john_doe TO sqlmesh; DROP OWNED BY john_doe; DROP ROLE john_doe'
podman exec pgmesh-postgresql rm -f /var/lib/postgresql/client_certs/john_doe.crt
systemctl --user restart pgmesh-pod
```

### Require Client Certificate from a Role

1. The developer [creates a certificate](#create-client-certificate) and sends you the
   file `postgresql.crt`, e.g. by email.
2. Register the certificate. Until then, logins of the developer may fail:
   ```sh
   podman exec -i pgmesh-postgresql pgmesh-add-certificate john_doe <postgresql.crt
   ```
3. Require the certificate at every login:
   ```sh
   podman exec pgmesh-postgresql psql -c 'GRANT requires_certificate TO john_doe'
   ```

To require certificates from all developers, register the certificate of each developer
and use `developer` instead of `john_doe` in step 3. To require no certificate anymore,
use `REVOKE requires_certificate FROM john_doe`.

### Create Client Certificate

The developer runs these commands on Linux:

```sh
mkdir -p ~/.postgresql && cd ~/.postgresql
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 3650 \
    -subj /CN=john_doe -addext basicConstraints=CA:FALSE \
    -keyout postgresql.key -out postgresql.crt
```

On Windows, the developer runs these commands in Git Bash, which is part of
[Git for Windows](https://gitforwindows.org/):

```sh
mkdir -p "$APPDATA/postgresql" && cd "$APPDATA/postgresql"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 3650 \
    -subj //CN=john_doe -addext basicConstraints=CA:FALSE \
    -keyout postgresql.key -out postgresql.crt
```

SQLMesh, psycopg and psql find the certificate in this folder automatically. The file
`postgresql.key` is secret and must stay on the developer's computer.
