#!/bin/bash
# Run pgmesh from the working tree in one pod, and show its logs until Ctrl+C.
#
# `tests/system/pod.py` runs the commands that systemd would run for the quadlets. So
# dev.sh needs no user-systemd, e.g. on WSL, and cannot drift from the quadlets.
set -euo pipefail

cd "$(dirname "$0")"
home=$PWD/.dev
config=$home/.config/pgmesh
drop_ins=$home/.config/containers/systemd/container.d
image=localhost/pgmesh:dev

# Without a value, podman takes the build argument from the environment, if it is set.
podman build --build-arg=POSTGRES_VERSION --tag "$image" .
mkdir -p "$config" "$drop_ins"
cp defaults.env "$config"
# `Pod` reads custom.env, which holds the settings of the developer.
touch "$config/custom.env"
ln -sf /etc/ssl/certs/ca-certificates.crt "$config/trusted_certs.pem"
# A drop-in in `container.d` replaces the released image in every container.
printf '[Container]\nImage=%s\n' "$image" >"$drop_ins/image.conf"

podman secret exists pgmesh_sqlmesh_password ||
    openssl rand -hex 16 | podman secret create pgmesh_sqlmesh_password -
podman secret exists pgmesh_domain_cert ||
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 3650 \
        -subj /CN=localhost -keyout - -out - 2>/dev/null |
    podman secret create pgmesh_domain_cert -

pod() {
    uv run python -c "from pathlib import Path; from tests.system.pod import Pod
Pod(Path('$home')).$1()"
}
# The volumes keep the data for the next run.
trap 'pod stop' EXIT
pod start
podman pod logs --follow --names pgmesh
