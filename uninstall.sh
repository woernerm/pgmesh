#!/bin/bash
# Remove pgmesh of the current user. Ask before deleting what a new installation cannot
# restore: the secrets, the user's own files and the volumes.
set -euo pipefail

# The release workflow replaces the placeholder. PGMESH_IMAGE allows a test of a local
# build. The script removes all images of the image's repository.
image=${PGMESH_IMAGE:-@REPOSITORY@}
config=~/.config/pgmesh
units=~/.config/containers/systemd/pgmesh

confirm() {
    read -rp "$1 [y/N] " answer </dev/tty
    [[ $answer == [yY]* ]]
}

# In contrast to a name, a pattern causes no error if pgmesh is not running.
systemctl --user stop 'pgmesh*'
rm -rf "$units"
systemctl --user daemon-reload

# podman's filter `reference` would also list other names of the same images.
podman images --format '{{.Repository}}:{{.Tag}}' | sed -n "\|^${image%:*}:|p" |
    xargs --no-run-if-empty podman rmi >/dev/null

# install.sh writes pgmesh-help.txt to the folder where it runs, and lists its path.
[ ! -f "$config/help_files" ] || xargs -d '\n' rm -f <"$config/help_files"
rm -f "$config"/{defaults.env,trusted_certs.pem,help_files}

podman secret exists pgmesh_domain_cert &&
    confirm "Also delete the secrets (domain certificate and sqlmesh password)?" &&
    podman secret rm --ignore pgmesh_domain_cert pgmesh_sqlmesh_password >/dev/null

[ -d "$config" ] &&
    confirm "Also delete your own files in $config, e.g. custom.env and custom.sql?" &&
    rm -r "$config"

podman volume exists pgmesh-models &&
    confirm "Also delete the SQLMesh project (volume pgmesh-models)?" &&
    podman volume rm pgmesh-models >/dev/null

podman volume exists pgmesh &&
    confirm "Also delete the PostgreSQL database with all its data (volume pgmesh)?" &&
    podman volume rm pgmesh >/dev/null

# Other services of the user may need lingering, so it stays enabled.
echo "pgmesh is removed. To disable lingering as well, run: loginctl disable-linger"
