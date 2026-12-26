# The pod runs PostgreSQL and the SQLMesh engine in two containers from this image.
ARG POSTGRES_VERSION=19.0
FROM docker.io/library/postgres:${POSTGRES_VERSION}-trixie

COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /usr/local/bin/uv

# The official images of PostgreSQL 17 and older keep the data in their own volume at
# /var/lib/postgresql/data. That volume covers the folder in pgmesh's volume, and
# `podman rm -v` deletes it when the container stops. The images of PostgreSQL 18 and
# newer use this folder in pgmesh's volume already.
ENV PGDATA=/var/lib/postgresql/${PG_MAJOR}/docker

# The engine runs with the system's Python and needs no packages from PyPI.
# `pgmesh-create-data` upgrades data of the previous major version with its programs.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends "postgresql-${PG_MAJOR}-cron" python3-psycopg \
        "postgresql-${PG_MAJOR}-credcheck" "postgresql-${PG_MAJOR}-pgaudit" \
        "postgresql-$((PG_MAJOR - 1))" "postgresql-$((PG_MAJOR - 1))-cron" \
    && rm -rf /var/lib/apt/lists/*

COPY postgresql/postgresql.conf postgresql/pg_hba.conf /usr/local/share/pgmesh/
COPY postgresql/initdb/ /usr/local/share/pgmesh/initdb/
# `install.sh` copies these files from the image to the host.
COPY defaults.env /usr/local/share/pgmesh/
COPY quadlets/ /usr/local/share/pgmesh/quadlets/
COPY postgresql/entrypoint.sh /usr/local/bin/
COPY --chmod=755 postgresql/create-data.sh /usr/local/bin/pgmesh-create-data
COPY --chmod=755 postgresql/add-certificate.sh /usr/local/bin/pgmesh-add-certificate
COPY --chmod=755 engine/engine.py /usr/local/bin/pgmesh-engine
# Both folders belong to `postgres`, the user that runs both containers:
# - /run/pgmesh holds the private key of the domain certificate.
# - When podman first mounts the empty volume `pgmesh-models` at /models, it sets
#   the owner of the volume's top folder to the owner of the image's /models. So the 
#   engine can delete the file `.reload` there.
RUN install --directory --owner=postgres --group=postgres /run/pgmesh /models

# Peer authentication requires that the operating system user and the role have the
# same name. Running as `postgres` lets `podman exec pgmesh-postgresql psql` log in
# without further options.
USER postgres

ENTRYPOINT []
CMD ["entrypoint.sh"]
